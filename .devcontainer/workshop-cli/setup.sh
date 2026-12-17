#!/usr/bin/env bash
# Prepares the codespace of the course "Depictio: build and share" as the Setup
# page of the lesson does on a laptop: the folder ~/depictio-workshop, the Python
# environment depictio-env in it with the CLI at the server's version, and the
# viralrecon run of episode 2, ready to unzip.
set -euo pipefail

VERSION="${DEPICTIO_VERSION:?DEPICTIO_VERSION is set in devcontainer.json}"
WORKSHOP="$HOME/depictio-workshop"
ZIP_URL="https://raw.githubusercontent.com/depictio/depictio-docs/main/docs/tutorials/workshop-cli/viralrecon.zip"

mkdir -p "$WORKSHOP" "$HOME/.depictio"
python3 -m venv "$WORKSHOP/depictio-env"
"$WORKSHOP/depictio-env/bin/pip" install --quiet --upgrade pip
"$WORKSHOP/depictio-env/bin/pip" install --quiet "depictio[multiqc]==${VERSION}"
"$WORKSHOP/depictio-env/bin/depictio" --version

# Episode 2 downloads this zip in the browser; here it is already in the folder.
curl -fsSL -o "$WORKSHOP/viralrecon.zip" "$ZIP_URL"

# Every new terminal: the environment active, in the workshop folder.
if ! grep -q "depictio-workshop/depictio-env" "$HOME/.bashrc"; then
  cat >> "$HOME/.bashrc" <<'RC'

# Depictio workshop: the CLI's environment, in the workshop folder.
source "$HOME/depictio-workshop/depictio-env/bin/activate"
cd "$HOME/depictio-workshop"
RC
fi
