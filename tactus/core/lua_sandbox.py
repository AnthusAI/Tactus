"""
Lua Sandbox - Safe, restricted Lua execution environment.

Provides a sandboxed Lua runtime with:
- Data format libraries restricted to working directory (Csv, Tsv, Parquet, Hdf5, Excel)
- File and Json primitives injected separately by runtime
- require() available but restricted to host-registered modules, .tac files from
  working directory, and Tactus stdlib modules
- No host access: the python bridge, io, os, load, loadfile, dofile, string.dump,
  package.loadlib and every debug function except getinfo are removed
- Python objects reached only through LuaObjectBoundary allow-lists
- Optional limits on memory and on time spent running Lua code
"""

import logging
import os
import re
import time
from typing import Any, Optional

from tactus.core.lua_object_boundary import LuaObjectBoundary

try:
    import lupa
    from lupa import LuaRuntime

    LUPA_AVAILABLE = True
except ImportError:
    LUPA_AVAILABLE = False
    LuaRuntime = None

logger = logging.getLogger(__name__)
HOST_MODULE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def validate_python_module_name(name: str) -> None:
    """Validate a host-provided Lua require() module name."""

    if not name or not isinstance(name, str):
        raise ValueError("Module name must be a non-empty string")
    if name.startswith("tactus."):
        raise ValueError("Host modules cannot use the reserved 'tactus.' namespace")
    if not HOST_MODULE_NAME_PATTERN.match(name):
        raise ValueError(
            "Host module names must be dotted identifiers, e.g. 'primus' or " "'vendor.module'"
        )


class LuaSandboxError(Exception):
    """Raised when Lua sandbox setup or execution fails."""

    pass


class LuaSandboxTimeBudgetExceeded(LuaSandboxError):
    """Raised when procedure code runs longer than its configured time budget."""


class LuaSandboxMemoryLimitExceeded(LuaSandboxError):
    """Raised when procedure code allocates more than its configured memory limit."""


LUA_INSTRUCTIONS_BETWEEN_TIME_BUDGET_CHECKS = 10_000
LONGEST_GAP_COUNTED_AS_LUA_EXECUTION_SECONDS = 0.25


class LuaExecutionTimeBudget:
    """
    Accumulates time spent running Lua instructions.

    The instruction-count hook ticks every LUA_INSTRUCTIONS_BETWEEN_TIME_BUDGET_CHECKS
    instructions. A gap between ticks longer than
    LONGEST_GAP_COUNTED_AS_LUA_EXECUTION_SECONDS is time spent outside Lua, such as
    waiting on a model call, and is not charged to the procedure.
    """

    def __init__(self, budget_seconds: float):
        self.budget_seconds = budget_seconds
        self.lua_execution_seconds = 0.0
        self.previous_tick_monotonic_seconds: Optional[float] = None
        self.exceeded = False

    def record_tick_and_report_exceeded(self) -> bool:
        current_monotonic_seconds = time.monotonic()
        if self.previous_tick_monotonic_seconds is not None:
            seconds_since_previous_tick = (
                current_monotonic_seconds - self.previous_tick_monotonic_seconds
            )
            if seconds_since_previous_tick <= LONGEST_GAP_COUNTED_AS_LUA_EXECUTION_SECONDS:
                self.lua_execution_seconds += seconds_since_previous_tick
        self.previous_tick_monotonic_seconds = current_monotonic_seconds
        if self.lua_execution_seconds > self.budget_seconds:
            self.exceeded = True
        return self.exceeded


class LuaSandbox:
    """Sandboxed Lua execution environment for procedure workflows."""

    def __init__(
        self,
        execution_context: Optional[Any] = None,
        strict_determinism: bool = False,
        base_path: Optional[str] = None,
        python_modules: Optional[dict[str, Any]] = None,
        memory_limit_megabytes: Optional[float] = None,
        time_budget_seconds: Optional[float] = None,
        procedure_code_access: Optional[Any] = None,
    ):
        """
        Initialize the Lua sandbox.

        Args:
            execution_context: Optional ExecutionContext for checkpoint scope tracking
            strict_determinism: If True, raise errors instead of warnings for non-deterministic ops
            base_path: Optional base path for file operations and require(). Defaults to cwd.
            python_modules: Optional host-provided Python modules available via require().
            memory_limit_megabytes: Optional cap on memory allocated by Lua code.
            time_budget_seconds: Optional cap on time spent running Lua code.
            procedure_code_access: The files and environment variables the operator allows.
        """
        from tactus.core.procedure_code_access import ProcedureCodeAccess

        self.procedure_code_access = procedure_code_access or ProcedureCodeAccess()
        if not LUPA_AVAILABLE:
            raise LuaSandboxError("lupa library not available. Install with: pip install lupa")

        # Store context for safe libraries
        self.execution_context = execution_context
        self.strict_determinism = strict_determinism

        # Fix base_path at initialization time to prevent security boundary expansion
        # This ensures file I/O libraries and require() always use the same base path,
        # even if the working directory changes later
        self.base_path = base_path or os.getcwd()
        self.python_modules = {}
        for name, module in (python_modules or {}).items():
            try:
                validate_python_module_name(name)
            except ValueError as exc:
                raise LuaSandboxError(str(exc)) from exc
            self.python_modules[name] = module

        self.object_boundary = LuaObjectBoundary()
        self.lua = LuaRuntime(
            register_eval=False,
            register_builtins=False,
            unpack_returned_tuples=True,
            attribute_handlers=self.object_boundary.attribute_handlers(),
            max_memory=0,
        )
        self.object_boundary.attach_lua_runtime(self.lua)
        self.memory_limit_megabytes = memory_limit_megabytes
        self.time_budget = (
            LuaExecutionTimeBudget(time_budget_seconds) if time_budget_seconds else None
        )

        self._remove_dangerous_modules()

        # Configure safe require/package
        self._setup_safe_require()

        # Setup safe globals
        self._setup_safe_globals()

        # Override byte-oriented Lua string functions with UTF-8-aware versions
        # to prevent multi-byte character corruption at the Lua/Python boundary
        self._setup_utf8_safe_strings()

        self._lock_shared_metatables()
        self._install_resource_limits()

        logger.debug("Lua sandbox initialized successfully")

    def _remove_dangerous_modules(self) -> None:
        """Remove everything that would let procedure code reach the host directly."""
        lua_globals = self.lua.globals()
        self._full_debug_library = lua_globals["debug"]
        self._private_text_chunk_loader = lua_globals["load"]

        for global_name in ("python", "io", "os", "dofile", "loadfile", "load"):
            lua_globals[global_name] = None

        self.lua.execute("""
            local loaded_modules = package.loaded
            for _, module_name in ipairs({"python", "io", "os", "debug"}) do
                loaded_modules[module_name] = nil
            end
            package.loadlib = nil
            package.cpath = ""
            string.dump = nil
            if debug then
                debug = { getinfo = debug.getinfo }
            end
            """)

    def _lock_shared_metatables(self) -> None:
        """Stop procedure code from reading or replacing metatables shared with the host."""
        self.lua.globals()["_tactus_metatable_probe"] = LuaObjectBoundary()
        self.lua.execute("""
            getmetatable("").__metatable = false
            getmetatable(_tactus_metatable_probe).__metatable = false
            _tactus_metatable_probe = nil
            """)

    def _install_resource_limits(self) -> None:
        if self.memory_limit_megabytes:
            self.lua.set_max_memory(int(self.memory_limit_megabytes * 1024 * 1024), total=False)
        if self.time_budget is None:
            return
        install_time_budget_hook = self.lua.eval("""
            function(full_debug_library, record_tick, instructions_between_ticks)
                local sethook = full_debug_library.sethook
                local error = error
                local budget_hook
                budget_hook = function()
                    if record_tick() then
                        sethook(budget_hook, "", 1)
                        error("Sandbox: time budget exceeded", 0)
                    end
                end
                sethook(budget_hook, "", instructions_between_ticks)
                local original_create = coroutine.create
                local original_wrap = coroutine.wrap
                coroutine.create = function(body)
                    local created = original_create(body)
                    sethook(created, budget_hook, "", instructions_between_ticks)
                    return created
                end
                coroutine.wrap = function(body)
                    local created = original_create(body)
                    sethook(created, budget_hook, "", instructions_between_ticks)
                    return function(...)
                        local results = table.pack(coroutine.resume(created, ...))
                        if not results[1] then
                            error(results[2], 0)
                        end
                        return table.unpack(results, 2, results.n)
                    end
                end
            end
            """)
        install_time_budget_hook(
            self._full_debug_library,
            self.time_budget.record_tick_and_report_exceeded,
            LUA_INSTRUCTIONS_BETWEEN_TIME_BUDGET_CHECKS,
        )

    def raise_if_resource_limit_exceeded(self) -> None:
        if self.time_budget is not None and self.time_budget.exceeded:
            raise LuaSandboxTimeBudgetExceeded(
                f"Procedure exceeded its time budget of {self.time_budget.budget_seconds} seconds"
            )

    def _setup_safe_require(self) -> None:
        """Configure require() to load only host modules, project .tac files and stdlib.

        Search order:
        1. package.preload
        2. Host-registered Python modules (explicit capabilities of the embedding app)
        3. .tac source files under base_path, then under the Tactus stdlib
        4. Tactus stdlib Python modules

        Source files are read by the host and compiled as text only, from search
        paths fixed at sandbox creation, so procedure code cannot widen them or
        load precompiled bytecode.

        Example:
            require("helpers/math")       -- loads from base_path/helpers/math.tac
            require("tactus.tools.done")  -- loads from stdlib/tac/tactus/tools/done.tac
        """
        import tactus

        package_root = os.path.dirname(tactus.__file__)
        stdlib_tac_path = os.path.join(package_root, "stdlib", "tac")
        self._module_source_roots = [
            os.path.realpath(self.base_path),
            os.path.realpath(stdlib_tac_path),
        ]

        raw_paths = [
            os.path.join(self.base_path, "?.tac"),
            os.path.join(self.base_path, "?", "init.tac"),
            os.path.join(stdlib_tac_path, "?.tac"),
            os.path.join(stdlib_tac_path, "?", "init.tac"),
        ]
        safe_path = ";".join(path.replace("\\", "/") for path in raw_paths)

        package = self.lua.globals()["package"]
        if not package:
            logger.warning("package module not available - require will not work")
            return

        package["path"] = safe_path
        package["cpath"] = ""
        self.lua.execute("for k in pairs(package.preload) do package.preload[k] = nil end")

        from tactus.stdlib.loader import StdlibModuleLoader

        self._stdlib_loader = StdlibModuleLoader(
            self,
            self.base_path,
            host_modules=getattr(self, "python_modules", {}),
        )
        install_searchers = self.lua.eval("""
            function(
                fixed_search_path,
                text_chunk_loader,
                read_module_source,
                host_python_loader,
                stdlib_python_loader
            )
                local searchpath = package.searchpath
                local preload_searcher = package.searchers[1]

                local function host_python_searcher(module_name)
                    local module_value = host_python_loader(module_name)
                    if module_value then
                        return function() return module_value end
                    end
                    return nil
                end

                local function tac_source_searcher(module_name)
                    local found_path, search_message = searchpath(module_name, fixed_search_path)
                    if not found_path then
                        return "\\n\\t" .. search_message
                    end
                    local source_text = read_module_source(found_path)
                    local chunk, compile_error = text_chunk_loader(
                        source_text, "@" .. found_path, "t"
                    )
                    if not chunk then
                        error(compile_error, 0)
                    end
                    return chunk, found_path
                end

                local function stdlib_python_searcher(module_name)
                    local module_value = stdlib_python_loader(module_name)
                    if module_value then
                        return function() return module_value end
                    end
                    return nil
                end

                local searchers = package.searchers
                for index = #searchers, 1, -1 do
                    searchers[index] = nil
                end
                searchers[1] = preload_searcher
                searchers[2] = host_python_searcher
                searchers[3] = tac_source_searcher
                searchers[4] = stdlib_python_searcher
            end
            """)
        install_searchers(
            safe_path,
            self._private_text_chunk_loader,
            self._read_module_source_for_require,
            self._stdlib_loader.create_host_loader_function(),
            self._stdlib_loader.create_loader_function(),
        )
        package["searchpath"] = None
        logger.debug("Configured safe require with paths: %s", safe_path)

    def _read_module_source_for_require(self, module_path: str) -> str:
        resolved_module_path = os.path.realpath(module_path)
        if not any(
            resolved_module_path == root or resolved_module_path.startswith(root + os.sep)
            for root in self._module_source_roots
        ):
            raise LuaSandboxError(
                f"Sandbox: module path is outside the allowed roots: {module_path}"
            )
        with open(resolved_module_path, "r", encoding="utf-8") as module_file:
            return module_file.read()

    def register_python_module(self, name: str, module: Any) -> None:
        """Register a host-provided Python module for Lua require().

        Registered modules are resolved by the same safe Python loader used for
        the Tactus stdlib. They are per-sandbox and do not expand filesystem
        search paths or enable arbitrary Python imports.
        """

        try:
            validate_python_module_name(name)
        except ValueError as exc:
            raise LuaSandboxError(str(exc)) from exc

        self.python_modules[name] = module
        if hasattr(self, "_stdlib_loader"):
            self._stdlib_loader.register_host_module(name, module)
        package = self.lua.globals()["package"]
        if package and package["loaded"]:
            package["loaded"][name] = None

    def _setup_safe_globals(self) -> None:
        """Setup safe global functions and utilities."""
        # Keep safe standard library functions
        # (These are already available by default, just documenting them)
        safe_global_symbols = {
            # Math
            "math",  # Math library (will be replaced with safe version if context available)
            "tonumber",  # Convert to number
            "tostring",  # Convert to string
            # String operations
            "string",  # String library
            # Table operations
            "table",  # Table library
            "pairs",  # Iterate over tables
            "ipairs",  # Iterate over arrays
            "next",  # Next element in table
            # Type checking
            "type",  # Get type of value
            "assert",  # Assertions
            "error",  # Raise error
            "pcall",  # Protected call (try/catch)
            # Other safe operations
            "select",  # Select arguments
            "unpack",  # Unpack table (Lua 5.1)
        }

        # Just log what's available - no need to explicitly set
        logger.debug("Safe Lua functions available: %s", ", ".join(safe_global_symbols))

        # Replace math and os libraries with safe versions if context available
        if self.execution_context is not None:
            self._install_context_safe_libraries()
            return  # Skip default os.date setup below

        self._install_fallback_os_date()

    def _install_context_safe_libraries(self) -> None:
        """Install safe math and os libraries based on execution context."""
        from tactus.utils.safe_libraries import (
            create_safe_math_library,
            create_safe_os_library,
        )

        def get_execution_context() -> Any:
            return self.execution_context

        safe_math_dict = create_safe_math_library(get_execution_context, self.strict_determinism)
        safe_os_dict = create_safe_os_library(
            get_execution_context,
            self.strict_determinism,
            environment_variable_value=lambda variable_name: (
                self.procedure_code_access.environment_variable_value(variable_name)
            ),
        )

        safe_math_table = self._dict_to_lua_table(safe_math_dict)
        safe_os_table = self._dict_to_lua_table(safe_os_dict)

        self.lua.globals()["math"] = safe_math_table
        self.lua.globals()["os"] = safe_os_table

        logger.debug("Installed safe math and os libraries with determinism checking")

    def _install_fallback_os_date(self) -> None:
        """Install a safe os.date() fallback when no execution context is available."""
        safe_os_table = self._build_fallback_os_table()
        self.lua.globals()["os"] = safe_os_table
        logger.debug("Added safe os.date() function")

    def _build_fallback_os_table(self) -> Any:
        """Build a Lua os table with a safe date() implementation."""
        from datetime import datetime, timezone

        def safe_date(format_string: Optional[str] = None) -> str:
            """Safe implementation of os.date() for timestamp generation."""
            now = datetime.now(timezone.utc)
            if format_string is None:
                # Return default format like Lua's os.date()
                return now.strftime("%a %b %d %H:%M:%S %Y")
            if format_string == "%Y-%m-%dT%H:%M:%SZ":
                # ISO 8601 format
                return now.strftime("%Y-%m-%dT%H:%M:%SZ")
            # Support Python strftime formats
            try:
                return now.strftime(format_string)
            except Exception:  # noqa: E722
                return now.strftime("%a %b %d %H:%M:%S %Y")

        return self.lua.table(date=safe_date)

    def _setup_utf8_safe_strings(self) -> None:
        """Override Lua's byte-oriented string functions with UTF-8-aware versions.

        Lua's built-in string library treats strings as raw byte sequences. Operations
        like string.sub() can split multi-byte UTF-8 characters (e.g. em-dashes are
        3 bytes: 0xE2 0x80 0x94), producing invalid UTF-8. When lupa converts these
        corrupted strings back to Python, it raises UnicodeDecodeError.

        This method injects UTF-8-aware replacements for the most dangerous operations:
        - string.sub: character-based substring instead of byte-based
        - string.len: character count instead of byte count
        - string.reverse: reverses characters, not bytes

        A utf8_clean() global is also provided as a safety net for any strings that
        may have been corrupted by operations we don't override.
        """
        self.lua.execute("""
            local _orig_string_sub = string.sub
            local _orig_string_len = string.len
            local _orig_string_rev = string.reverse

            -- UTF-8 iterator: yields start_pos, char_string for each character
            local function utf8_chars(s)
                local chars = {}
                local i = 1
                local len = #s  -- byte length
                while i <= len do
                    local b = string.byte(s, i)
                    local char_len
                    if b < 128 then
                        char_len = 1
                    elseif b >= 194 and b <= 223 then
                        char_len = 2
                    elseif b >= 224 and b <= 239 then
                        char_len = 3
                    elseif b >= 240 and b <= 244 then
                        char_len = 4
                    else
                        -- Invalid start byte, treat as single byte
                        char_len = 1
                    end
                    -- Clamp to string boundary
                    if i + char_len - 1 > len then
                        char_len = len - i + 1
                    end
                    chars[#chars + 1] = _orig_string_sub(s, i, i + char_len - 1)
                    i = i + char_len
                end
                return chars
            end


            -- UTF-8 aware string.sub
            string.sub = function(s, i, j)
                if type(s) ~= "string" then return _orig_string_sub(s, i, j) end
                -- Fast path: ASCII-only strings have no multi-byte characters
                if not s:find("[\\128-\\255]") then
                    return _orig_string_sub(s, i, j)
                end
                local chars = utf8_chars(s)
                local n = #chars
                j = j or n
                -- Handle negative indices (Lua convention)
                if i < 0 then i = n + 1 + i end
                if j < 0 then j = n + 1 + j end
                if i < 1 then i = 1 end
                if j > n then j = n end
                if i > j then return "" end
                local parts = {}
                for idx = i, j do
                    parts[#parts + 1] = chars[idx]
                end
                return table.concat(parts)
            end

            -- UTF-8 aware string.len
            string.len = function(s)
                if type(s) ~= "string" then return _orig_string_len(s) end
                if not s:find("[\\128-\\255]") then
                    return _orig_string_len(s)
                end
                return #utf8_chars(s)
            end

            -- UTF-8 aware string.reverse
            string.reverse = function(s)
                if type(s) ~= "string" then return _orig_string_rev(s) end
                if not s:find("[\\128-\\255]") then
                    return _orig_string_rev(s)
                end
                local chars = utf8_chars(s)
                local parts = {}
                for i = #chars, 1, -1 do
                    parts[#parts + 1] = chars[i]
                end
                return table.concat(parts)
            end

            -- Global utility: clean invalid UTF-8 sequences in a string
            function utf8_clean(s)
                if type(s) ~= "string" then return s end
                if not s:find("[\\128-\\255]") then return s end
                local result = {}
                local i = 1
                local len = #s
                while i <= len do
                    local b = string.byte(s, i)
                    if b < 128 then
                        result[#result + 1] = _orig_string_sub(s, i, i)
                        i = i + 1
                    elseif b >= 194 and b <= 223 then
                        if i + 1 <= len
                            and string.byte(s, i+1) >= 128
                            and string.byte(s, i+1) <= 191 then
                            result[#result + 1] = _orig_string_sub(s, i, i+1)
                            i = i + 2
                        else
                            result[#result + 1] = "?"
                            i = i + 1
                        end
                    elseif b >= 224 and b <= 239 then
                        if i + 2 <= len
                            and string.byte(s, i+1) >= 128 and string.byte(s, i+1) <= 191
                            and string.byte(s, i+2) >= 128 and string.byte(s, i+2) <= 191 then
                            result[#result + 1] = _orig_string_sub(s, i, i+2)
                            i = i + 3
                        else
                            result[#result + 1] = "?"
                            i = i + 1
                        end
                    elseif b >= 240 and b <= 244 then
                        if i + 3 <= len
                            and string.byte(s, i+1) >= 128 and string.byte(s, i+1) <= 191
                            and string.byte(s, i+2) >= 128 and string.byte(s, i+2) <= 191
                            and string.byte(s, i+3) >= 128 and string.byte(s, i+3) <= 191 then
                            result[#result + 1] = _orig_string_sub(s, i, i+3)
                            i = i + 4
                        else
                            result[#result + 1] = "?"
                            i = i + 1
                        end
                    else
                        result[#result + 1] = "?"
                        i = i + 1
                    end
                end
                return table.concat(result)
            end
        """)
        logger.debug("Installed UTF-8 safe string overrides (sub, len, reverse, utf8_clean)")

    def setup_assignment_interception(self, callback: Any) -> None:
        """
        Setup assignment interception on global scope to capture variable definitions.

        This allows capturing assignments like: greeter = Agent {...}
        The callback will be invoked with (name, value) whenever a new global is assigned.

        Args:
            callback: Python function or Lua function to call on assignment
                     Should accept (name: str, value: Any) -> None

        Example usage:
            sandbox.setup_assignment_interception(lambda name, val: print(f"{name} = {val}"))
            sandbox.execute("greeter = Agent {...}")  # Triggers callback
        """
        # Store callback in Lua globals so metatable can access it
        self.lua.globals()["_tactus_intercept_callback"] = callback

        # Set metatable directly on _G (don't replace _G with proxy table)
        lua_code = """
        local mt = {
            __newindex = function(t, key, value)
                -- Call the Python callback if it exists
                if _tactus_intercept_callback then
                    _tactus_intercept_callback(key, value)
                end
                -- Actually set the value
                rawset(t, key, value)
            end
        }
        setmetatable(_G, mt)
        """

        try:
            self.lua.execute(lua_code)
            logger.debug("Assignment interception enabled with metatable on _G")
        except Exception as exception:
            logger.error(
                "Failed to setup assignment interception: %s",
                exception,
                exc_info=True,
            )
            raise LuaSandboxError(f"Could not setup assignment interception: {exception}")

    def set_execution_context(self, context: Any) -> None:
        """
        Set or update execution context and refresh safe libraries.

        Args:
            context: ExecutionContext instance
        """
        self.execution_context = context
        # Re-setup safe globals with context
        self._setup_safe_globals()
        logger.debug("ExecutionContext attached to LuaSandbox")

    def inject_primitive(self, name: str, primitive_obj: Any) -> None:
        """
        Inject a Python primitive object into Lua globals.

        Args:
            name: Name of the primitive in Lua (e.g., "State", "Worker")
            primitive_obj: Python object to expose to Lua
        """
        self.lua.globals()[name] = self.object_boundary.convert_python_value_for_lua(primitive_obj)
        logger.debug("Injected primitive '%s' into Lua sandbox", name)

    def set_global(self, name: str, value: Any) -> None:
        """
        Set a global variable in Lua.

        Args:
            name: Name of the global variable
            value: Value to set (can be Python object, dict, etc.)
        """
        self.lua.globals()[name] = self._convert_python_value_to_lua(value)
        logger.debug("Set global '%s' in Lua sandbox", name)

    def _convert_python_value_to_lua(self, value: Any) -> Any:
        return self.object_boundary.convert_python_value_for_lua(value)

    def _dict_to_lua_table(self, python_dict: dict) -> Any:
        return self.object_boundary.convert_python_value_for_lua(python_dict)

    def execute(self, lua_code: str) -> Any:
        """
        Execute Lua code in the sandbox.

        Args:
            lua_code: Lua code string to execute

        Returns:
            Result of the Lua code execution

        Raises:
            LuaSandboxError: If execution fails
        """
        try:
            logger.debug("Executing Lua code (%s bytes)", len(lua_code))
            result = self.lua.execute(lua_code)
            self.raise_if_resource_limit_exceeded()
            logger.debug("Lua execution completed successfully")
            return result

        except Exception as exception:
            # Host-managed suspension signals cross the Python/Lua boundary as
            # their original Python exceptions. They are runtime outcomes, not
            # sandbox failures, and must reach TactusRuntime unchanged in both
            # direct Lua and legacy YAML execution modes.
            from tactus.core.exceptions import (
                ProcedureWaitingForChildren,
                ProcedureWaitingForHuman,
                ProcedureWaitingForTime,
            )

            if isinstance(
                exception,
                (
                    ProcedureWaitingForHuman,
                    ProcedureWaitingForChildren,
                    ProcedureWaitingForTime,
                ),
            ):
                raise
            if isinstance(exception, LuaSandboxError):
                raise
            self.raise_if_resource_limit_exceeded()
            if isinstance(exception, lupa.LuaMemoryError):
                raise LuaSandboxMemoryLimitExceeded(
                    f"Procedure exceeded its memory limit of {self.memory_limit_megabytes} MB"
                ) from exception
            if isinstance(exception, lupa.LuaError):
                error_message = str(exception)
                logger.error("Lua execution error: %s", error_message)
                raise LuaSandboxError(f"Lua runtime error: {error_message}")

            logger.error("Sandbox execution error: %s", exception)
            raise LuaSandboxError(f"Sandbox error: {exception}")

    def eval(self, lua_expression: str) -> Any:
        """
        Evaluate a Lua expression and return the result.

        Args:
            lua_expression: Lua expression to evaluate

        Returns:
            Result of the expression

        Raises:
            LuaSandboxError: If evaluation fails
        """
        try:
            result = self.lua.eval(lua_expression)
            return result

        except lupa.LuaError as exception:
            error_message = str(exception)
            logger.error("Lua eval error: %s", error_message)
            raise LuaSandboxError(f"Lua eval error: {error_message}")

    def get_global(self, name: str) -> Any:
        """Get a value from Lua global scope."""
        return self.lua.globals()[name]

    def create_lua_table(self, python_dict: Optional[dict[str, Any]] = None) -> Any:
        """
        Create a Lua table from a Python dictionary.

        Args:
            python_dict: Python dictionary to convert (or None for empty table)

        Returns:
            Lua table object
        """
        if python_dict is None:
            # Create empty Lua table
            return self.lua.table()

        # Create and populate Lua table
        lua_table = self.lua.table()
        for key, value in python_dict.items():
            lua_table[key] = self._convert_python_value_to_lua(value)

        return lua_table

    def lua_table_to_dict(self, lua_table: Any) -> dict[str, Any]:
        """
        Convert a Lua table to a Python dictionary.

        Args:
            lua_table: Lua table object

        Returns:
            Python dictionary
        """
        result = {}

        try:
            # Use Lua's pairs() to iterate
            for key, value in self.lua.globals().pairs(lua_table):
                # Convert Lua values to Python types
                if isinstance(value, self.lua.table_from):
                    # Recursively convert nested tables
                    result[key] = self.lua_table_to_dict(value)
                else:
                    result[key] = value

        except Exception as exception:
            logger.warning("Error converting Lua table to dict: %s", exception)
            # Fallback: try direct iteration
            try:
                for key in lua_table:
                    result[key] = lua_table[key]
            except Exception:  # noqa: E722
                pass

        return result
