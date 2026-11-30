# Security and privacy

This tool handles company financial records and filing credentials.

* Company data and credentials are kept **outside** the tool's folder, in a data folder you choose. Credentials
  are stored encrypted (scrypt + AES-GCM) with a passphrase only you know. Never commit a data folder,
  `sources.local.json`, a GnuCash file, a backup, or anything from `runs/` (it holds copies of your books).
* Backups (`backup` command) can be passphrase-protected. Keep them private.
* If you find a security problem, please report it privately (use the repository's "Report a vulnerability" feature,
  or contact the maintainer) instead of opening a public issue.
* When asking for help in an issue, remove company names, numbers, UTRs, bank details, credentials and addresses
  from any log or file you paste.
