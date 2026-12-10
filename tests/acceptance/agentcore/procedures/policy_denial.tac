Policy([[
@id("baseline")
permit (principal, action, resource);

@id("no_file_write")
forbid (principal, action == Tactus::Action::"file.write", resource);
]])

Procedure {
    function(input)
        local written, failure = pcall(File.write, "/tmp/acceptance_probe.txt", "probe")
        return { file_write_allowed = written, failure = tostring(failure) }
    end
}
