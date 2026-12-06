# Security

## Reporting a vulnerability

Open a private security advisory on the repository, or email the maintainer. Please do
not open a public issue for an unfixed vulnerability.

## What this project does and does not protect

* **The service has no accounts.** Anyone who can reach its address can browse your
  catalogue, rate titles, mark things watched and operate the television. Treat the
  address as a secret and keep it on a private network.
* **Write requests are origin-checked.** `POST` endpoints compare the `Host` and
  `Origin` headers with the address the service is bound to, so a page on another
  origin cannot drive your television.
* **The watch-capture endpoint needs a shared secret** (`TVSHELF_TOKEN`). Without it,
  `POST /api/event` refuses everything.
* **Watch links are verified.** A link is only opened when it is HTTPS, on a host you
  listed for that service, with no credentials and no unusual port.
* **The database is plain SQLite** and holds your ratings and your history. It is
  never uploaded anywhere. Protect the file the way you protect any personal data.

## Hardening notes

* Bind to `127.0.0.1` and publish through a reverse proxy or Tailscale Serve. Do not
  bind to `0.0.0.0` on a host with a public address.
* Keep `~/.config/tv-shelf/env` at mode 0600.
* Do not enable Tailscale Funnel on the catalogue unless you intend to publish it to
  the internet, and put authentication in front of it if you do.
