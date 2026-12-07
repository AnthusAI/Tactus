@id("models")
@description("Agents may use OpenAI models")
permit(principal, action == Action::"llm.chat", resource)
  when { resource.provider == "openai" };

@id("tools")
permit(principal, action == Action::"tool.call", resource);

@id("egress")
permit(principal, action == Action::"egress.request", resource);

@id("slack-post-cap")
@description("At most 3 Slack posts per 10 minutes")
forbid(principal, action == Action::"egress.request", resource)
  when { resource.destination == "slack" && resource.method == "POST"
         && context.history.slack_posts_last_ten_minutes >= 3 };

@id("no-exfiltration-after-secrets")
@description("No outbound posts once secrets were read")
forbid(principal, action == Action::"egress.request", resource)
  when { resource.method == "POST" && context.history.secrets_read };
