# Security Policy

## Supported Versions

Only the latest version on the `main` branch is actively maintained.

## Reporting a Vulnerability

If you discover a security vulnerability in this project, please **do not open a public GitHub issue**.

Instead, report it privately via one of these channels:

- **GitHub Private Vulnerability Reporting:** [Security Advisories](https://github.com/dmoo500/unifi-network-diagram/security/advisories/new)
- **Email:** open a GitHub Security Advisory and we will coordinate there.

Please include:
- A description of the vulnerability
- Steps to reproduce
- Potential impact
- Any suggested fix (optional)

You can expect an acknowledgement within **48 hours** and a resolution or status update within **7 days**.

## Security Considerations for Users

This script communicates directly with your local UniFi controller. To keep your network secure:

- **Never commit `.env`** – it contains credentials. The `.gitignore` already excludes it.
- **Use a read-only account** – the script only needs **Network – View Only** permissions. Do not use a super-admin account.
- **Run only on trusted networks** – the script disables SSL certificate verification by default (UDM devices use self-signed certs). Do not run it over untrusted or public networks.
- **Keep dependencies updated** – Dependabot is configured to open PRs when `requests` or other dependencies have security updates.
