--[[
Example: Dogwood policy over what procedure code does

The procedure itself, not an agent, reads a notes file, writes a report and
sends a notification by calling a tool directly. The policy lets it write only
into reports/ and forbids notifying anyone outside example.com.
See "Procedure code" in docs/POLICY.md.

To run this example (no model needed):
tactus run examples/84-policy-procedure-code.tac --no-sandbox

To run its specifications:
tactus test examples/84-policy-procedure-code.tac --mock
]]--

notify = Tool {
    description = "Send a notification",
    input = {
        to = field.string{required = true},
        text = field.string{required = true}
    },
    function(arguments)
        return "notified " .. arguments.to
    end
}

Policy([[
@id("baseline")
permit (principal, action, resource);

@id("reports_folder_only")
@description("This procedure may only write into reports/")
forbid (principal, action == Tactus::Action::"file.write", resource)
unless { context.input.path like "reports/*" };

@id("internal_notifications_only")
forbid (principal, action == Tactus::Action::"notify", resource)
unless { context.input.to like "*@example.com" };
]])

Procedure {
    input = { notify_address = field.string{default = "team@example.com"} },
    output = {
        report_written = field.boolean{required = true},
        stray_write_refused = field.string{required = true},
        notified = field.boolean{required = true}
    },
    function(input)
        File.write("reports/summary.txt", "All quiet.")
        local stray_write_succeeded, stray_write_failure = pcall(function()
            File.write("summary.txt", "All quiet.")
        end)
        local notify_succeeded = pcall(function()
            notify({to = input.notify_address, text = "The summary is ready."})
        end)
        return {
            report_written = File.exists("reports/summary.txt"),
            stray_write_refused = tostring(stray_write_failure),
            notified = notify_succeeded
        }
    end
}

Specifications([[
Feature: Policy governs procedure code

  Scenario: Writing outside reports/ is refused
    When the procedure runs
    Then the procedure should complete successfully
    And the output report_written should be true
    And the file.write action should be denied by policy rule "reports_folder_only"
    And the file.write action should be permitted by policy rule "baseline"

  Scenario: A direct tool call to an outside address is refused
    Given the input notify_address is "someone@elsewhere.com"
    When the procedure runs
    Then the procedure should complete successfully
    And the output notified should be false
    And the notify action should be denied by policy rule "internal_notifications_only"
]])
