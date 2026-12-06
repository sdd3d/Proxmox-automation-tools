python3 - <<'PY'
code = r'''#!/usr/bin/env bash
set -euo pipefail
trap 'echo "[!] Error on line $LINENO: command \"$BASH_COMMAND\" exited with status $?"' ERR

CSV_FILE="/admin-tools/users.csv"
REALM="pve"
MIN_VMID=300
IFACE_FILE="/etc/network/interfaces"

TARGET_USER=""
AUTO_YES=0

for arg in "$@"; do
  case "$arg" in
    --yes|-y)
      AUTO_YES=1
      ;;
    *)
      TARGET_USER="${arg,,}"
      ;;
  esac
done

clean_field() {
  local val="$1"
  val="${val//$'\r'/}"
  val="${val#"${val%%[![:space:]\"\']*}"}"
  val="${val%"${val##*[![:space:]\"\']}"}"
  printf '%s' "$val"
}

declare -a STUDENTS=()

if [[ -n "$TARGET_USER" ]]; then
  STUDENTS+=("$TARGET_USER")
else
  if [[ ! -f "$CSV_FILE" ]]; then
    echo "[!] Error: $CSV_FILE not found and no target username specified."
    echo "Usage: $0 [username] [--yes]"
    exit 1
  fi

  LINE_NUM=0
  while IFS=',' read -u 3 -r raw_index raw_user _rest; do
    LINE_NUM=$((LINE_NUM + 1))
    trimmed_line="${raw_index//$'\r'/}"
    trimmed_line="${trimmed_line#"${trimmed_line%%[![:space:]]*}"}"

    if [[ "$LINE_NUM" -eq 1 && "${trimmed_line,,}" == *"index"* ]]; then
      continue
    fi
    if [[ "$trimmed_line" == \#* ]]; then
      continue
    fi

    username=$(clean_field "${raw_user:-}")
    username="${username,,}"
    [[ -z "$username" ]] && continue
    STUDENTS+=("$username")
  done 3< <({ cat "$CSV_FILE"; echo ""; })
fi

if [[ ${#STUDENTS[@]} -eq 0 ]]; then
  echo "[!] No active student usernames found in $CSV_FILE to clean up. Exiting."
  exit 0
fi

echo "=========================================================="
echo "TEARDOWN TARGETS (${#STUDENTS[@]} student(s)):"
echo "  Users:   ${STUDENTS[*]}"
echo "  Scope:   VMs with ID >= ${MIN_VMID} matching '<student>-*', @${REALM} accounts, and student vmbr bridges"
echo "=========================================================="

if [[ "$AUTO_YES" -eq 0 ]]; then
  read -r -p "Are you sure you want to permanently destroy these VMs, users, and bridges? [y/N]: " CONFIRM
  if [[ "${CONFIRM,,}" != "y" && "${CONFIRM,,}" != "yes" ]]; then
    echo "[*] Aborted. No changes were made."
    exit 0
  fi
fi

BRIDGES_REMOVED=0

for student in "${STUDENTS[@]}"; do
  FULL_USER="${student}@${REALM}"
  echo "----------------------------------------------------------"
  echo "Cleaning up student: $FULL_USER"
  echo "----------------------------------------------------------"

  # 1. Find, stop, and destroy all VMs >= 300 belonging to this student
  MATCHING_VMIDS=$(qm list | awk -v prefix="${student}-" -v min_id="$MIN_VMID" '
    NR>1 && $1 >= min_id && index($2, prefix) == 1 { print $1 }
  ')

  if [[ -n "$MATCHING_VMIDS" ]]; then
    for vmid in $MATCHING_VMIDS; do
      vm_name=$(qm list | awk -v id="$vmid" '$1 == id {print $2}')
      if qm status "$vmid" </dev/null | grep -q "running"; then
        echo "  [*] Stopping VM $vmid ($vm_name)..."
        qm stop "$vmid" --skiplock 1 </dev/null || true
      fi
      echo "  [-] Destroying VM $vmid ($vm_name) and purging disks..."
      qm destroy "$vmid" --purge 1 --destroy-unreferenced-disks 1 </dev/null
    done
  else
    echo "  [*] No VMs (>= $MIN_VMID) found for $student"
  fi

  # 2. Remove Proxmox VE user account
  if pveum user list --output-format json </dev/null 2>/dev/null | grep -Fq "\"userid\":\"$FULL_USER\""; then
    pveum user delete "$FULL_USER" </dev/null
    echo "  [-] Deleted Proxmox user $FULL_USER"
  else
    echo "  [*] Proxmox user $FULL_USER does not exist"
  fi

  # 3. Unregister and remove the student's isolated bridge block from /etc/network/interfaces
  if grep -Fq "# BEGIN STUDENT BRIDGE: ${student}" "$IFACE_FILE"; then
    BR_NAME=$(awk -v marker="# BEGIN STUDENT BRIDGE: ${student}" '
      $0 == marker {found=1; next}
      found && /^iface vmbr/ {print $2; exit}
    ' "$IFACE_FILE")
    if [[ -n "${BR_NAME:-}" ]]; then
      ifdown "$BR_NAME" 2>/dev/null || true
      ip link delete "$BR_NAME" type bridge 2>/dev/null || true
    fi
    awk -v start="# BEGIN STUDENT BRIDGE: ${student}" -v end="# END STUDENT BRIDGE: ${student}" '
      $0 == start {skip=1; next}
      $0 == end {skip=0; next}
      !skip {print}
    ' "$IFACE_FILE" > "${IFACE_FILE}.tmp" && mv "${IFACE_FILE}.tmp" "$IFACE_FILE"
    BRIDGES_REMOVED=$((BRIDGES_REMOVED + 1))
    echo "  [-] Removed bridge ${BR_NAME:-unknown} from $IFACE_FILE"
  else
    echo "  [*] No bridge block found for $student in $IFACE_FILE"
  fi
done

if [[ "$BRIDGES_REMOVED" -gt 0 ]]; then
  echo "[*] Reloading Proxmox network configuration (ifreload -a)..."
  rm -f /var/run/network/ifstate.vmbr1*
  ifreload -a
fi

echo "=========================================================="
echo "Cleanup complete! All targeted VMs, users, and bridges have been removed."
exit 0
'''
with open("/admin-tools/cleanup-v10.py", "w") as f:
    f.write(code)
PY
chmod +x /admin-tools/cleanup-v10.py && bash -n /admin-tools/cleanup-v10.py && /admin-tools/cleanup-v10.py
