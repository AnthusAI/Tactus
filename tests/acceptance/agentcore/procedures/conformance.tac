Procedure {
    input = {
        scenario = field.string{required = false},
        count = field.number{required = false},
        resume_at = field.string{required = false},
        approval_timeout_seconds = field.number{required = false},
    },
    function(input)
        if input.count ~= nil then
            local running_total = 0
            for number = 1, input.count do
                running_total = running_total + number
            end
            return { total = running_total }
        end

        if input.scenario == "approval" then
            local approved = Human.approve({
                message = "Publish it?",
                timeout = input.approval_timeout_seconds or 3600,
                default = false,
            })
            return { approved = approved }
        end

        if input.scenario == "defer" then
            Procedure.defer({ key = "cooling-off", resume_at = input.resume_at, reason = "wait" })
            return { done = true }
        end

        if input.scenario == "children" then
            local wait = Procedure.await_children({
                mode = "all",
                children = {
                    { id = "alpha", payload = { count = 3 } },
                    { id = "beta", payload = { count = 4 } },
                },
            })
            local statuses = {}
            for _, child in ipairs(wait.children) do
                statuses[#statuses + 1] = child.status
            end
            return { statuses = statuses }
        end

        error("unknown scenario " .. tostring(input.scenario))
    end
}
