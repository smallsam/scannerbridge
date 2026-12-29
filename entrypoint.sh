#!/bin/sh
# Starts as root only to take over the data folder. The bridge itself runs as a user who may do nothing but open
# ports below 1024.
set -e
umask 077
if [ "$(id -u)" = 0 ]; then
	data=${DATA_DIR:-/data}
	[ "$(stat -c %u "$data")" = 10001 ] || chown -R 10001:10001 "$data"
	exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs \
		--inh-caps=-all,+net_bind_service --ambient-caps=-all,+net_bind_service \
		python -m scannerbridge "$@"
fi
exec python -m scannerbridge "$@"
