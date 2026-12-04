# Proxmox-automation-tools
This was created by using AI but modiified and maintained by the author.

If you have a EOF issue with either file it is best to run the following commands at least once:

For usercreate.py:
sed -i '/^EOF$/d' ./userdelete.py

For userdelete.py:
sed -i '/^cat << /d; /^EOF$/d; /^chmod +x/d' ./userdelete.py

How to execute the commands(these have to live on the proxmox server):
For usercreate.py:
python3 ./usercreate.py -f users.csv

For userdelete.py:
python3 ./userdelete.py -f users.csv

Date Create: 12-3-2026
Users Tested: Rider68 & TK on Discord

Deployv3.py
is a automation script that deployes VM's based on a user categorization (generic/cyber)
