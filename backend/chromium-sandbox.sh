#!/bin/sh
# Playwright starts this launcher from the worker. Keep the worker's media access
# and give Chromium only the fresh profile directory Playwright allocated for it.
set -eu

profile=
for argument in "$@"; do
    case "$argument" in
        --user-data-dir=/tmp/playwright_chromiumdev_profile-*)
            profile=${argument#--user-data-dir=}
            if [ "${profile%/*}" != /tmp ] || [ -L "$profile" ] || [ ! -d "$profile" ] ||
                [ "$(stat -c %u -- "$profile")" != 0 ]; then
                echo 'Chromium needs a fresh Playwright profile under /tmp.' >&2
                exit 1
            fi
            chown --no-dereference words-page:words-page "$profile"
            ;;
    esac
done
if [ -z "$profile" ]; then
    echo 'Chromium needs its own profile directory.' >&2
    exit 1
fi

for binary in /opt/pw-browsers/chromium_headless_shell-*/chrome-linux/headless_shell; do
    if [ -x "$binary" ]; then
        exec /usr/bin/setpriv --reuid words-page --regid words-page --clear-groups \
            --reset-env --no-new-privs "$binary" "$@"
    fi
done
echo 'The installed Chromium Headless Shell could not be found.' >&2
exit 1
