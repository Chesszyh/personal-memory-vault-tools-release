export function providerLabel(provider) {
  return { openai: "ChatGPT", claude: "Claude", deepseek: "DeepSeek", pi: "Pi" }[provider] || provider || "归档";
}

export function accountLabel(source = {}) {
  return source.account_email || ({'new-chatgpt-account':'新账号', 'legacy-chatgpt-account':'旧账号'}[source.identity_scope] || source.identity_scope || '账号');
}

export function snapshotLabel(snapshot) {
  if (!snapshot) return '未选择快照';
  if (snapshot.source?.kind === 'pi_session') return 'Pi 会话';
  const provider = snapshot.source?.provider;
  const prefix = provider && provider !== "openai" ? `${providerLabel(provider)} · ` : "";
  return `${snapshot.captured_at.slice(0, 10)} · ${prefix}${accountLabel(snapshot.source)}`;
}
