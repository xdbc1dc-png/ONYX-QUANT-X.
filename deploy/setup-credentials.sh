#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this script as root." >&2
    exit 1
fi

install -d -o root -g root -m 700 /etc/onyx-quantx
file=/etc/onyx-quantx/credentials.env
if [ -L "$file" ]; then
    echo "Refusing a symbolic-link credentials file." >&2
    exit 1
fi
if [ ! -e "$file" ]; then
    install -o root -g root -m 600 /dev/null "$file"
elif [ ! -f "$file" ]; then
    echo "Credentials path must be a regular file." >&2
    exit 1
else
    chown root:root "$file"
    chmod 600 "$file"
fi
echo "Credentials file is ready for local editing."
