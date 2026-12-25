#!/bin/sh
# Starts Nx FineTuningApp. A program that lacks a system library ends without a word on
# a desktop, so this looks first and says what is missing.
program="$(dirname "$(readlink -f "$0")")/nx-finetuningapp.bin"

# The way `ldd` asks: the system lists the libraries and does not run the program.
missing="$(LC_ALL=C LD_TRACE_LOADED_OBJECTS=1 "$program" 2>&1 |
  sed -n -e 's/^[[:space:]]*\([^ ]*\) => not found$/\1/p' -e "s/.*version \`\([^']*\)' not found.*/\1/p" |
  sort -u | tr '\n' ' ')"
[ -z "$missing" ] && exec "$program" "$@"

text="Nx FineTuningApp cannot start, because this computer lacks: $missing

Install the DEB or RPM package of the app, which brings along what it needs. Or ask IT to install these libraries."
echo "$text" >&2
unset LD_LIBRARY_PATH
if command -v zenity >/dev/null; then zenity --error --no-markup --title='Nx FineTuningApp' --text="$text"
elif command -v kdialog >/dev/null; then kdialog --title 'Nx FineTuningApp' --error "$text"
elif command -v xmessage >/dev/null; then xmessage -center "$text"
elif command -v notify-send >/dev/null; then notify-send --urgency=critical 'Nx FineTuningApp' "$text"
fi
exit 127
