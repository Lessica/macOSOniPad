#!/bin/bash
# Read-only inventory of what the J418 baseband boot needs, to be run as root inside macOS on the
# iPad (any kernel build, modem untouched). It mounts nothing and writes nothing: it reads the mount
# table and lists file names and sizes on volumes that are already mounted. File contents are never
# read. UUIDs and runs of ten or more hex digits are masked (a chip identifier in a file name is only
# fourteen), so the output holds no device identifiers.
#
#   sudo tools/j418_inventory.sh > inventory.txt
#
# What it answers (docs/j418-cellular/offline-07.md):
#   1. Is the personalized baseband firmware folder still on Preboot, with bbticket.der in it?
#   2. Is the factory data (calibration, provisioning, PAC) reachable?
#   3. Which NVM files does the Baseband Data volume hold?
#   4. Which hardware model does this userland report?
set -u

mask() { sed -E 's/[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}/<uuid>/g; s/[0-9A-Fa-f]{10,}/<hex>/g'; }

list() { # label, directory, depth
  local label=$1 dir=$2 depth=$3
  if [ ! -d "$dir" ]; then echo "  $label: not present ($dir)" | mask; return; fi
  local count
  count=$(find "$dir" -maxdepth "$depth" -type f 2>/dev/null | wc -l | tr -d ' ')
  echo "  $label: $count file(s) under $dir" | mask
  find "$dir" -maxdepth "$depth" -type f -exec stat -f '    %z %N' {} + 2>/dev/null | sort -k2 | head -200 | mask
}

echo "== model"
sysctl -n hw.model hw.targettype hw.product 2>/dev/null | paste -sd' ' -
sw_vers 2>/dev/null | paste -sd' ' -

echo "== mounted volumes (device, mount point, flags)"
mount | grep -E "apfs" | sed -E 's/ \(apfs, /  [/; s/\)$/]/' | mask

echo "== 1. personalized baseband firmware"
found=0
for preboot in /System/Volumes/Preboot /private/preboot /Volumes/Preboot*; do
  [ -d "$preboot" ] || continue
  for dir in "$preboot"/*/usr/local/standalone/firmware/Baseband "$preboot"/*/usr/standalone/firmware/Baseband; do
    [ -d "$dir" ] || continue
    found=1
    list "firmware" "$dir" 3
    ticket=$(find "$dir" -maxdepth 3 -name bbticket.der 2>/dev/null | head -1)
    [ -n "$ticket" ] && echo "  bbticket.der: present" || echo "  bbticket.der: missing"
  done
done
[ $found = 1 ] || echo "  no Baseband firmware folder found on a mounted Preboot volume"
list "macOS default path" /usr/local/standalone/firmware/Baseband 3

echo "== 2. factory data"
for dir in /private/var/hardware/FactoryData/System/Library/Caches/com.apple.factorydata \
           /System/Volumes/Hardware/FactoryData/System/Library/Caches/com.apple.factorydata \
           /Volumes/Hardware/FactoryData/System/Library/Caches/com.apple.factorydata \
           /System/Library/Caches/com.apple.factorydata; do
  if [ -d "$dir" ]; then
    total=$(find "$dir" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')
    echo "  $dir: $total file(s)"
    # FDR file names are <class>-<instance>; only the class is printed.
    find "$dir" -maxdepth 1 -type f 2>/dev/null | sed -E 's#.*/##; s/-.*//' | sort | uniq -c | awk '{printf "    %s x%s\n", $2, $1}' | head -80
    for class in bbcl bbpv bbpc bbst bbdy; do
      n=$(find "$dir" -maxdepth 1 -type f -name "$class-*" 2>/dev/null | wc -l | tr -d ' ')
      echo "    class $class: $n"
    done
  else
    echo "  not present ($dir)"
  fi
done

echo "== 3. baseband data"
for dir in "/Volumes/Baseband Data" /private/var/wireless/baseband_data; do
  list "nvm" "$dir" 4
done

echo "== 4. kernel services"
for class in AppleBaseband AppleConvergedIPCICEBBControl AppleConvergedIPCPDPManager IOAppleConvergedIPCInterface AppleCellularDataPlaneInt1 AppleIPAppender; do
  n=$(ioreg -r -c "$class" -d 1 2>/dev/null | grep -c "class $class\|<class $class")
  echo "  $class: $n"
done
