#!/bin/bash
# Passive snapshot. Never print raw registry properties, addresses, logs or volume identifiers.
# Run in a bounded session on the host. No sudo, file creation, mounts or service actions.
set -u
export LC_ALL=C
case "${1:-}" in
    "") fixture="" ;;
    --fixture) fixture="${2:?fixture directory required}"; [ -d "$fixture" ] || exit 2 ;;
    *) exit 2 ;;
esac

capture_j418() {
    local name="$1"
    shift
    if [ -n "$fixture" ]; then
        /bin/cat "$fixture/$name" 2>/dev/null
    else
        "$@" 2>/dev/null
    fi
}

# Failures are unknown. A successful, nonempty snapshot without a match is absent.
flag_j418() {
    local result=unknown
    if [ -n "$2" ]; then
        result=absent
        if printf '%s\n' "$2" | /usr/bin/grep -Eq "$3"; then result=present; fi
    fi
    printf '%s=%s\n' "$1" "$result"
}

model=$(capture_j418 model /usr/sbin/sysctl -n hw.model) || model=""
if [ "$model" != "J418AP" ]; then
    printf 'target=unconfirmed\n'
    exit 1
fi
printf 'target=J418AP\n'
drivers=$(capture_j418 drivers /usr/bin/kmutil showloaded) || drivers=""
[[ "$drivers" == *com.apple.* ]] || drivers=""
for driver in AppleBasebandI19 AppleConvergedIPCBBControl; do
    flag_j418 "loaded.$driver" "$drivers" "com[.]apple[.]driver[.]$driver([[:space:]]|$)"
done

registry=$(capture_j418 services /usr/sbin/ioreg -p IOService -w0) || registry=""
[[ "$registry" == *"<class "* ]] || registry=""
for class in AppleBasebandI19 AppleConvergedPCIICEBB AppleConvergedIPCICEBBControl \
             AppleConvergedIPCPDPManager AppleCellularDataPlaneInt1 AppleCellularDataPacketPoolInt1; do
    flag_j418 "service.$class" "$registry" "<class $class[,>]"
done
flag_j418 pci.baseband "$registry" 'baseband-pcie(@[^[:space:]]+)?[[:space:]]+<class IOPCIDevice[,>]'
interfaces=$(capture_j418 interfaces /sbin/ifconfig -l) || interfaces=""
[[ " $interfaces " == *" lo0 "* ]] || interfaces=""
flag_j418 network.pdp "$interfaces" '(^|[[:space:]])pdp_ip[0-9]+([[:space:]]|$)'
volumes=$(capture_j418 volumes /sbin/mount) || volumes=""
[[ "$volumes" == *" on / "* ]] || volumes=""
flag_j418 volume.stock_path "$volumes" ' on /(private/)?var/wireless/baseband_data [(]'
flag_j418 volume.desktop_path "$volumes" ' on /Volumes/Baseband[ -]Data [(]'
