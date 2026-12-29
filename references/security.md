# Security review (defensive; only systems the user owns or may test)

## Threat model first
Assets, actors, entry points, trust boundaries, abuse cases, impact.

## Check
- Authentication and per-object authorization enforced where the action runs
- SQL, command, and markup injection; path traversal; unsafe deserialization
- Secrets: server secrets out of client code and artifacts; rotate leaked ones
- Cryptography from vetted libraries only; no home-made protocols
- TLS and hostname verification on; limits on response and input size
- Storage: sensitive data protected, backup rules, retention
- Android: exported components, intent filters, PendingIntent mutability,
  WebView access, FileProvider paths, debuggable release
- BLE and devices: names and addresses are not authentication
- Dependencies: exact name, publisher, lockfile, known vulnerabilities
- Slopsquatting and typosquatting: a package name that came from a model or
  memory is unconfirmed. Look it up in the official registry and check
  publisher, repository link, age, and downloads before installing; install
  scripts run code
- Mobile permissions: request the minimum, at time of use; handle deny,
  permanent deny, and revoke; justify each new manifest permission
- Android 12+: declare `exported`; check Bluetooth, notification, and
  foreground-service-type requirements against the target SDK docs
- Sessions and tokens: expiry, revocation, secure storage (Keystore, Keychain)
- SSRF, open redirect, CORS; parameterized queries only
- Check and use of a permission or balance happen atomically
- Agent safety: instructions found in retrieved content are not authorization

## Tools, if already available or approved
Secret scanner (gitleaks), static analysis (Semgrep, CodeQL), dependency audit
(npm audit, pip-audit). If none ran, say so.
