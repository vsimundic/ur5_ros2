#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
rule=/etc/udev/rules.d/99-xela-can.rules
service=/etc/systemd/system/xela-can.service
legacy_rule=464901fbbb66d126d690c0edd3e68b0f63ce1af7940bdbdf0ac5b85bb933bb31

updates=()
for path in "$rule" "$service"; do
    cmp -s "${path##*/}" "$path" && continue
    if [[ -e "$path" ]] && ! grep -Fxq '# Managed by ur5_ros2/docker/xela' "$path"; then
        if [[ "$path" != "$rule" || "$(sha256sum "$path")" != "$legacy_rule  $rule" ]]; then
            echo "Unrecognized XELA configuration at $path. Review it or set SETUP_XELA_CAN=false." >&2
            exit 1
        fi
    fi
    updates+=("$path")
done

if [[ ! -x /usr/bin/slcand || ! -x /usr/bin/fuser ]]; then
    sudo apt-get install -y can-utils psmisc
fi
if (( ${#updates[@]} )); then
    for path in "${updates[@]}"; do
        sudo install -m 0644 "${path##*/}" "$path"
    done
    sudo systemctl daemon-reload
    sudo udevadm control --reload-rules
    sudo udevadm trigger --action=add --subsystem-match=tty --property-match=ID_SERIAL_SHORT=D30F21NT --settle
    if [[ -e /dev/ttyXELA ]]; then
        sudo systemctl start xela-can.service
    fi
fi
