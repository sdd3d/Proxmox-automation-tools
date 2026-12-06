#!/usr/bin/env bash
set -euo pipefail
trap 'echo "[!] Error on line $LINENO: command \"$BASH_COMMAND\" exited with status $?"' ERR

CSV_FILE="/admin-tools/users.csv"
REALM="pve"
START_VMID=300
IFACE_FILE="/etc/network/interfaces"

if [[ ! -f "$CSV_FILE" ]]; then
  echo "[!] Error: $CSV_FILE not found."
  exit 1
fi

clean_field() {
  local val="$1"
  val="${val//$'\r'/}"
  val="${val#"${val%%[![:space:]\"\']*}"}"
  val="${val%"${val##*[![:space:]\"\']}"}"
  printf '%s' "$val"
}

declare -a USER_ROWS=()
LINE_NUM=0
INVALID_COUNT=0

# Read 9-column CSV: index,username,password,first,last,email,role,comment,profile
while IFS=',' read -u 3 -r raw_index raw_user raw_pass raw_first raw_last raw_email raw_role raw_comment raw_profile _extra; do
  LINE_NUM=$((LINE_NUM + 1))

  trimmed_line="${raw_index//$'\r'/}"
  trimmed_line="${trimmed_line#"${trimmed_line%%[![:space:]]*}"}"

  if [[ "$LINE_NUM" -eq 1 && "${trimmed_line,,}" == *"index"* ]]; then
    continue
  fi
  if [[ "$trimmed_line" == \#* ]]; then
    continue
  fi

  row_index=$(clean_field "${raw_index:-}")
  username=$(clean_field "${raw_user:-}")
  username="${username,,}"
  password=$(clean_field "${raw_pass:-}")
  first_name=$(clean_field "${raw_first:-}")
  last_name=$(clean_field "${raw_last:-}")
  email=$(clean_field "${raw_email:-}")
  role=$(clean_field "${raw_role:-}")
  comment=$(clean_field "${raw_comment:-}")
  profile=$(clean_field "${raw_profile:-}")

  if [[ -z "$row_index" && -z "$username" && -z "$password" && -z "$role" && -z "$profile" ]]; then
    continue
  fi

  if [[ -z "$row_index" || -z "$username" || -z "$password" || -z "$role" || -z "$profile" ]]; then
    echo "[!] Line ${LINE_NUM} skipped (missing required field): index='${row_index}' user='${username}' role='${role}' profile='${profile}'"
    INVALID_COUNT=$((INVALID_COUNT + 1))
    continue
  fi

  if [[ ! "$username" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
    echo "[!] Line ${LINE_NUM} skipped (invalid DNS username '${username}'): must contain only letters, numbers, and hyphens"
    INVALID_COUNT=$((INVALID_COUNT + 1))
    continue
  fi

  if [[ "${profile,,}" != "cyber" && "${profile,,}" != "generic" ]]; then
    echo "[!] Line ${LINE_NUM} skipped (invalid profile '${profile}' for user '${username}'): must be 'cyber' or 'generic'"
    INVALID_COUNT=$((INVALID_COUNT + 1))
    continue
  fi

  comment="${comment//|/-}"
  USER_ROWS+=("${row_index}|${username}|${password}|${first_name}|${last_name}|${email}|${role}|${comment}|${profile,,}")
done 3< <({ cat "$CSV_FILE"; echo ""; })

TOTAL_USERS=${#USER_ROWS[@]}
if [[ "$TOTAL_USERS" -eq 0 ]]; then
  echo "[!] No valid users found in $CSV_FILE (Invalid rows: ${INVALID_COUNT}). Exiting."
  exit 1
fi

HAS_CYBER=0
HAS_GENERIC=0
for row in "${USER_ROWS[@]}"; do
  IFS='|' read -r _ _ _ _ _ _ _ _ p <<< "$row"
  [[ "$p" == "cyber" ]] && HAS_CYBER=1
  [[ "$p" == "generic" ]] && HAS_GENERIC=1
done

if [[ "$HAS_CYBER" -eq 1 && "$HAS_GENERIC" -eq 0 ]]; then
  DETECTED_MODE="cyber"
elif [[ "$HAS_CYBER" -eq 0 && "$HAS_GENERIC" -eq 1 ]]; then
  DETECTED_MODE="generic"
else
  DETECTED_MODE="both"
fi

echo "[*] Loaded ${TOTAL_USERS} valid user(s) from $CSV_FILE [Mode: ${DETECTED_MODE} | Skipped invalid: ${INVALID_COUNT}]."

PFSENSE_TEMPLATE_ID=113
GENERIC_TEMPLATE_ID=115

CURRENT_VMID="$START_VMID"
get_next_vmid() {
  while qm status "$CURRENT_VMID" &>/dev/null || pct status "$CURRENT_VMID" &>/dev/null; do
    CURRENT_VMID=$((CURRENT_VMID + 1))
  done
  local allocated="$CURRENT_VMID"
  CURRENT_VMID=$((CURRENT_VMID + 1))
  echo "$allocated"
}

find_vmid_by_name() {
  local target_name="$1"
  qm list | awk -v name="$target_name" 'NR>1 && $2 == name {print $1; exit}'
}

get_next_vmbr() {
  local idx=10
  while ip link show "vmbr${idx}" &>/dev/null || grep -rq "vmbr${idx}" "$IFACE_FILE" /etc/network/interfaces.d/ 2>/dev/null; do
    idx=$((idx + 1))
  done
  echo "vmbr${idx}"
}

create_student_bridge() {
  local student="$1"

  if grep -Fq "# BEGIN STUDENT BRIDGE: ${student}" "$IFACE_FILE"; then
    awk -v marker="# BEGIN STUDENT BRIDGE: ${student}" '
      $0 == marker {found=1; next}
      found && /^iface vmbr/ {print $2; exit}
    ' "$IFACE_FILE"
    return 0
  fi

  local br_name
  br_name=$(get_next_vmbr)

  printf '\n# BEGIN STUDENT BRIDGE: %s\nauto %s\niface %s inet manual\n\tbridge-ports none\n\tbridge-stp off\n\tbridge-fd 0\n#Student LAN bridge for %s\n# END STUDENT BRIDGE: %s\n' \
    "$student" "$br_name" "$br_name" "$student" "$student" >> "$IFACE_FILE"

  ifreload -a
  echo "$br_name"
}

USER_FLAG="--users"
ROLE_FLAG="--roles"

grant_strict_vm_acl() {
  local vmid="$1"
  local full_user="$2"
  local role="$3"
  pveum acl modify "/vms/${vmid}" "$USER_FLAG" "$full_user" "$ROLE_FLAG" "$role" --propagate 0 </dev/null
}

PROCESSED_COUNT=0

for row in "${USER_ROWS[@]}"; do
  IFS='|' read -r row_index username password first_name last_name email role comment profile <<< "$row"
  FULL_USER="${username}@${REALM}"
  declare -a USER_VMIDS=()

  echo "=========================================================="
  echo "Processing [#${row_index}] ($((PROCESSED_COUNT + 1))/${TOTAL_USERS}): $FULL_USER (${first_name} ${last_name}) | Profile: '$profile'"
  echo "=========================================================="

  if pveum user list --output-format json </dev/null 2>/dev/null | grep -Fq "\"userid\":\"$FULL_USER\""; then
    echo "[*] User $FULL_USER already exists (skipping user creation)"
  else
    pveum user add "$FULL_USER" \
      --password "$password" \
      --firstname "$first_name" \
      --lastname "$last_name" \
      --email "$email" \
      --comment "$comment" </dev/null 2>/dev/null && echo "[+] Created user $FULL_USER ($first_name $last_name <$email>)" || echo "[*] User $FULL_USER already exists"
  fi

  pveum acl delete "/" "$USER_FLAG" "$FULL_USER" "$ROLE_FLAG" "$role" </dev/null 2>/dev/null || true
  pveum acl delete "/vms" "$USER_FLAG" "$FULL_USER" "$ROLE_FLAG" "$role" </dev/null 2>/dev/null || true

  STUDENT_BRIDGE=$(create_student_bridge "$username")
  echo "[+] Student LAN Bridge ready: $STUDENT_BRIDGE (Comment: Student LAN bridge for $username)"

  PFSENSE_NAME="${username}-Master-St-Pf-fw"
  EXISTING_PF_ID=$(find_vmid_by_name "$PFSENSE_NAME")

  if [[ -n "$EXISTING_PF_ID" ]]; then
    PFSENSE_VMID="$EXISTING_PF_ID"
    echo "[*] pfSense VM '$PFSENSE_NAME' already exists (ID: $PFSENSE_VMID) — skipping clone"
  else
    PFSENSE_VMID=$(get_next_vmid)
    qm clone "$PFSENSE_TEMPLATE_ID" "$PFSENSE_VMID" --name "$PFSENSE_NAME" --full true </dev/null
    qm set "$PFSENSE_VMID" \
      --net0 "virtio,bridge=vmbr1" \
      --net1 "virtio,bridge=${STUDENT_BRIDGE}" \
      --description "Index: ${row_index} | Student: ${first_name} ${last_name} (${username}) | Profile: ${profile} | LAN: ${STUDENT_BRIDGE} | ${comment}" </dev/null
    echo "[+] Cloned pfSense ($PFSENSE_NAME, ID: $PFSENSE_VMID) [WAN: vmbr1, LAN: $STUDENT_BRIDGE] (Stopped)"
  fi

  grant_strict_vm_acl "$PFSENSE_VMID" "$FULL_USER" "$role"
  USER_VMIDS+=("$PFSENSE_VMID")

  case "$profile" in
    cyber)
      CYBER_SOURCES=(100 101 104)
      TOTAL_CYBER=${#CYBER_SOURCES[@]}
      IDX=1
      for SRC_ID in "${CYBER_SOURCES[@]}"; do
        SRC_NAME=$(qm config "$SRC_ID" | awk -F': ' '/^name:/ {print $2}' | tr '.' '-')
        NEW_VM_NAME="${username}-${SRC_NAME:-cyber}-${IDX}"
        EXISTING_ID=$(find_vmid_by_name "$NEW_VM_NAME")

        if [[ -n "$EXISTING_ID" ]]; then
          NEW_VMID="$EXISTING_ID"
          echo "--> [*] Cyber VM $IDX of $TOTAL_CYBER '$NEW_VM_NAME' already exists (ID: $NEW_VMID) — skipping clone"
        else
          NEW_VMID=$(get_next_vmid)
          echo "--> Cloning Cyber VM $IDX of $TOTAL_CYBER from Master $SRC_ID ($SRC_NAME) -> $NEW_VM_NAME ($NEW_VMID)..."
          qm clone "$SRC_ID" "$NEW_VMID" --name "$NEW_VM_NAME" --full true </dev/null

          qm set "$NEW_VMID" \
            --net0 "virtio,bridge=${STUDENT_BRIDGE}" \
            --description "Index: ${row_index} | Student: ${first_name} ${last_name} (${username}) | Profile: cyber | Source: ${SRC_ID} | ${comment}" </dev/null
          echo "    [+] Cloned $NEW_VM_NAME ($NEW_VMID) [Stopped]"
        fi

        grant_strict_vm_acl "$NEW_VMID" "$FULL_USER" "$role"
        USER_VMIDS+=("$NEW_VMID")
        IDX=$((IDX + 1))
      done
      ;;

    generic)
      if ! qm status "$GENERIC_TEMPLATE_ID" &>/dev/null; then
        echo "[!] Error: Master VM $GENERIC_TEMPLATE_ID does not exist!"
        exit 1
      fi

      SRC_NAME=$(qm config "$GENERIC_TEMPLATE_ID" | awk -F': ' '/^name:/ {print $2}' | tr '.' '-')
      NEW_VM_NAME="${username}-${SRC_NAME:-Student-Zorin}"
      EXISTING_ID=$(find_vmid_by_name "$NEW_VM_NAME")

      if [[ -n "$EXISTING_ID" ]]; then
        NEW_VMID="$EXISTING_ID"
        echo "--> [*] Generic VM '$NEW_VM_NAME' already exists (ID: $NEW_VMID) — skipping clone"
      else
        if qm status "$GENERIC_TEMPLATE_ID" | grep -q "running"; then
          echo "[!] Error: Master VM $GENERIC_TEMPLATE_ID is currently RUNNING. Stop it first with: qm stop $GENERIC_TEMPLATE_ID"
          exit 1
        fi

        NEW_VMID=$(get_next_vmid)
        echo "--> Cloning Generic VM from Master $GENERIC_TEMPLATE_ID ($SRC_NAME) -> $NEW_VM_NAME ($NEW_VMID)..."
        qm clone "$GENERIC_TEMPLATE_ID" "$NEW_VMID" --name "$NEW_VM_NAME" --full true </dev/null

        qm set "$NEW_VMID" \
          --net0 "virtio,bridge=${STUDENT_BRIDGE}" \
          --description "Index: ${row_index} | Student: ${first_name} ${last_name} (${username}) | Profile: generic | Source: ${GENERIC_TEMPLATE_ID} | ${comment}" </dev/null
        echo "    [+] Cloned $NEW_VM_NAME ($NEW_VMID) [Stopped]"
      fi

      grant_strict_vm_acl "$NEW_VMID" "$FULL_USER" "$role"
      USER_VMIDS+=("$NEW_VMID")
      ;;
  esac

  if ! ip link show "$STUDENT_BRIDGE" | grep -q "UP"; then
    echo "[!] Warning: Bridge $STUDENT_BRIDGE is not UP for $username!"
  else
    echo "[✓] Verified bridge $STUDENT_BRIDGE is UP | Exclusive VM access for $FULL_USER: ${USER_VMIDS[*]}"
  fi

  PROCESSED_COUNT=$((PROCESSED_COUNT + 1))
done

echo "=========================================================="
echo "Finished! Mode: [${DETECTED_MODE}] | Processed ${PROCESSED_COUNT} of ${TOTAL_USERS} user(s) starting at VMID ${START_VMID}."
exit 0
