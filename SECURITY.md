# Security and privacy

Run InterviewLoop on a trusted Windows account. Keep the HTTP service bound to loopback. Do not expose it through a proxy, tunnel or shared network. Other processes running under your account can read local files.

- Keep `config.json`, `data/`, audio, chat archives, model weights and résumé sources out of Git. Local settings and indexes are stored on disk without application-level encryption.
- Model calls can send questions, transcripts and retrieved excerpts to the endpoint you select. Check the endpoint and the materials assigned to each role. Only record sessions with permission.
- Project history is opt-in. Only select projects you control. Redaction is best effort. Check every excerpt before sharing it or approving a change. Treat retrieved instructions as untrusted content.
- Only preview trusted LaTeX sources. Back up your files before enabling writeback. Never point an MCP client you do not trust at your local library.

If you discover a security issue, use GitHub's private vulnerability reporting feature if available, or ask the maintainer for a private contact channel without posting sensitive details. Include a minimal synthetic example and the affected version. Never upload your real settings, conversations or recordings.
