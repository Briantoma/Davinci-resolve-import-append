#!/usr/bin/env bash
# Installs the script, the Finder Quick Action and the Silverstack post-step.
cd "$(dirname "$0")" || exit 1

DEST="$HOME/Library/Services/resolve_import_append"
mkdir -p "$DEST"
cp resolve_import_append.py "$DEST/"
[ -f "$DEST/media_file_extensions.txt" ] || cp media_file_extensions.txt "$DEST/"

rsync -a --delete "Import and Append to Resolve.workflow/" \
  "$HOME/Library/Services/Import and Append to Resolve.workflow/"
/System/Library/CoreServices/pbs -update

SST="$HOME/Library/Application Support/Pomfort/SilverstackXT9/Scripts"
if [ -d "$SST" ]; then
  cp Import_Append_to_Resolve.lua "$SST/"
  echo "Silverstack post-step installed in $SST"
fi

echo "Installed. Enable 'Import and Append to Resolve' in Finder > Quick Actions > Customise."
