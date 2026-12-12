# Agent skills for Tactus

Skills that teach coding agents to write Tactus. Each folder is one skill in the Agent Skills format: a `SKILL.md` with instructions, plus the files it refers to.

| Skill | Use it when |
| --- | --- |
| [writing-tactus](writing-tactus/SKILL.md) | An agent is asked to write, change, check or explain a Tactus procedure |

To use one, copy the folder into your agent's skills directory (for Claude Code, `.claude/skills/` in a project or `~/.claude/skills/`).

The example procedure in each skill is run by the test suite (`tests/test_agent_skills.py`), so the syntax a skill teaches stays correct.
