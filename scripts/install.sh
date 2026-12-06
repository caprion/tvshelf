#!/usr/bin/env bash
# Install TV Shelf as a service on this machine.
#
#   ./scripts/install.sh
#
# It creates the configuration directory, copies the systemd units, and tells you
# the two things only you can do: put a TMDB token in the env file, and start the
# first catalogue build.
set -euo pipefail

home="${HOME}"
config_dir="${home}/.config/tv-shelf"
state_dir="${home}/.local/state/tvshelf"
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> creating ${config_dir}"
mkdir -p "${config_dir}" "${state_dir}"

if [ ! -f "${config_dir}/config.json" ]; then
    cp "${repo_dir}/examples/config.example.json" "${config_dir}/config.json"
    echo "    wrote an example config to ${config_dir}/config.json — edit it"
fi

if [ ! -f "${config_dir}/env" ]; then
    umask 077
    cp "${repo_dir}/.env.example" "${config_dir}/env"
    chmod 600 "${config_dir}/env"
    echo "    wrote ${config_dir}/env — put your TMDB token in it, then: chmod 600 ${config_dir}/env"
fi

echo "==> installing systemd units"
mkdir -p "${home}/.config/systemd/user"
cp "${repo_dir}"/deploy/*.service "${repo_dir}"/deploy/*.timer "${home}/.config/systemd/user/"
systemctl --user daemon-reload

echo "==> enabling the service and the nightly timer"
systemctl --user enable --now tvshelf.service
systemctl --user enable --now tvshelf-refresh.timer

cat <<'NEXT'

Next:

  1. Edit ~/.config/tv-shelf/config.json — your subscriptions, region, languages.
  2. Put your TMDB token in ~/.config/tv-shelf/env   (chmod 600)
  3. Build the first catalogue:   cd ~/tv-shelf && python3 -m tvshelf.refresh --all
  4. Check it:                    curl -s http://127.0.0.1:8765/api/stats
  5. Publish it privately:        tailscale serve --bg --https=8444 --set-path /stremio http://127.0.0.1:8765/stremio
  6. Read docs/SETUP.md for the rest, docs/FIRETV.md for the television.

NEXT
