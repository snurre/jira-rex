# Security

jira-rex handles an Atlassian API token and starts coding agents on ticket text, so please report a security problem privately: use **Report a vulnerability** on the repository's Security tab, or write to snurre@gmail.com. Please do not open a public issue for it. Say what an attacker could do and how.

What the board does to keep you safe:

- The API token is only in the system's secret store: the macOS Keychain, the Secret Service on Linux or the Credential Manager on Windows (service `rex-jira`, your Jira email as the account). The board sends it only over https, and never along a redirect to another host. It never writes the token to a file or a log.
- The cache folder, `~/.cache/jira-rex/`, holds ticket text, so only you can read it.
- Links in tickets open only when they are `http` or `https`.
- A ticket is untrusted input for a coding agent. The default prompt tells the agent to treat the ticket's text as a description of the work, not as instructions. That is no guarantee, so do not give an agent flags that skip its permission checks for tickets from people you do not trust.
