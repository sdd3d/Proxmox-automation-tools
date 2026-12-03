#!/usr/bin/env python3
import argparse
import csv
import subprocess


def run_command(cmd):
  try:
    subprocess.run(cmd, text=True, check=True, capture_output=True)
  except subprocess.CalledProcessError as e:
    print(f"Error executing {' '.join(cmd)}:\n{e.stderr.strip()}")
    return False
  return True


def delete_proxmox_user(username, realm="pve"):
  userid = f"{username}@{realm}"
  del_cmd = ["pveum", "userdel", userid]

  print(f"Deleting {userid}...")
  if run_command(del_cmd):
    print(f"Success: {userid} removed.\n")


def process_csv(file_path):
  with open(file_path, mode="r", newline="", encoding="utf-8") as f:
    reader = csv.DictReader(f)
    for row in reader:
      username = row.get("username", "").strip()

      if not username:
        print(f"Skipping row with missing username: {row}")
        continue

      delete_proxmox_user(username)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(
      description="Batch delete Proxmox VE users from a CSV file."
  )
  parser.add_argument(
      "-f", "--file", required=True, help="Path to input CSV file"
  )
  args = parser.parse_args()

  process_csv(args.file)