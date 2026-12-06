# Reaching it privately

The service binds to `127.0.0.1` on purpose. Something has to put a reachable address
in front of it, and that something should be under your control.

## Option 1 — Tailscale Serve (recommended)

Tailscale gives every device on your tailnet a stable address, and Tailscale Serve
publishes a service over HTTPS without opening a port to the internet.

On the machine running the service:

```sh
tailscale serve --bg --https=8444 --set-path /stremio http://127.0.0.1:8765/stremio
```

That publishes `https://your-host:8444/stremio/manifest.json`, reachable from any
device on the tailnet and from nowhere else.

The whole web interface can be published the same way:

```sh
tailscale serve --bg --https=8444 http://127.0.0.1:8765
```

### Notes

* **Serve, not Funnel.** Funnel publishes to the open internet. Serve is tailnet-only
  and needs no certificate management. Use Funnel only if you genuinely want the
  add-on to be installable by strangers, and understand that your catalogue is then
  world-readable.
* **The television needs the tailnet.** If your Fire TV does not run Tailscale, it
  cannot reach a tailnet address. Options: install Tailscale on the television (it
  runs on Fire TV), put the host and the television on the same LAN and publish on the
  LAN address, or use a public reverse proxy with authentication.
* **MagicDNS names** look like `device-name.tailnet-name.ts.net`. They are stable and
  they resolve only inside the tailnet.

### Reversing it

```sh
tailscale serve --https=8444 off
tailscale serve status
```

## Option 2 — a reverse proxy you already run

Caddy, nginx, Traefik, whatever you like. The only requirements are HTTPS and a
forwarded `Host` header, because the service checks it on write requests.

```caddy
shelf.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

## Option 3 — the local network only

For a television on the same LAN as the service, bind to the LAN address and use a
certificate you trust:

```sh
python -m tvshelf.server --host 192.0.2.10 --port 8765
```

Plain HTTP works on a LAN for the add-on only if Stremio accepts it; in practice
Fire TV Stremio wants HTTPS, so use a real certificate.

## Security checklist

* Bind to `127.0.0.1` and publish through a proxy. Do not bind to `0.0.0.0` on a
  machine with a public address.
* The service has no accounts. Anyone who can reach it can browse your catalogue,
  rate things, and operate the television. Treat the address as a secret.
* If you publish to the internet, put authentication in front of it — an authenticating
  proxy, or a tailnet with Funnel disabled.
* The write endpoints check that the `Host` and `Origin` headers match the address the
  service is bound to, so a page on another origin cannot drive your television.
* The watch-capture agent needs the shared secret in `TVSHELF_TOKEN`; without it,
  `POST /api/event` refuses everything.

## Which address goes where

| consumer | address |
|---|---|
| browser on your phone or laptop | the published address |
| Stremio on the television | the published address, over HTTPS |
| watch-capture agent on the same machine | `http://127.0.0.1:8765` |
| watch-capture agent on another machine | the published address, with the token |
