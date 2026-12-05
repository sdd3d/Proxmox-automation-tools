#!/usr/bin/env python3
import argparse
import csv
import subprocess


def run_command(cmd, input_text=None):
  try:
    subprocess.run(
        cmd, input=input_text, text=True, check=True, capture_output=True
    )
  except subprocess.CalledProcessError as e:
    print(f"Error executing {' '.join(cmd)}:\n{e.stderr.strip()}")
    return False
  return True


def create_proxmox_user(username, password, role, email=None, realm="pve"):
  userid = f"{username}@{realm}"

  # 1. Create the user account
  add_cmd = ["pveum", "useradd", userid]
  if email:
    add_cmd.extend(["-email", email])

  print(f"Creating {userid}...")
  if not run_command(add_cmd):
    return

  # 2. Set the password via stdin
  passwd_cmd = ["pveum", "passwd", userid]
  if not run_command(passwd_cmd, input_text=f"{password}\n{password}\n"):
    return

  # 3. Assign the role at the root (/) path
  acl_cmd = ["pveum", "aclmod", "/", "-user", userid, "-role", role]
  if not run_command(acl_cmd):
    return

  print(f"Success: {userid} configured with role {role}.\n")


def process_csv(file_path):
  with open(file_path, mode="r", newline="", encoding="utf-8") as f:
    reader = csv.DictReader(f)
    for row in reader:
      username = row.get("username", "").strip()
      password = row.get("password", "").strip()
      role = row.get("role", "").strip()
      email = row.get("email", "").strip() or None

      if not (username and password and role):
        print(f"Skipping incomplete row: {row}")
        continue

      create_proxmox_user(username, password, role, email)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(
      description="Batch create Proxmox VE users from a CSV file."
  )
  parser.add_argument(
      "-f", "--file", required=True, help="Path to input CSV file"
  )
  args = parser.parse_args()

  process_csv(args.file)