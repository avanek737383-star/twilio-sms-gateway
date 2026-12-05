#!/usr/bin/env python3
"""Run interactively on the NUC; credentials are hidden and never printed."""
from pathlib import Path
import getpass
import json
import os
import re
import subprocess

if os.geteuid()!=0:
    raise SystemExit('Run with sudo on the NUC.')
config_path=Path('/root/myserver/phone-config.json')
config=json.loads(config_path.read_text())
sid=input('Twilio Account SID for the account owning your phone number: ').strip()
if not re.fullmatch(r'AC[0-9a-fA-F]{32}',sid):
    raise SystemExit('Account SID format invalid; no changes made.')
token=getpass.getpass('Twilio LIVE account Auth Token (hidden): ').strip()
if not re.fullmatch(r'[0-9a-fA-F]{32}',token):
    raise SystemExit('Auth Token format invalid; no changes made.')
config.update({'account_sid':sid,'twilio_auth_token':token})
temporary=config_path.with_suffix('.tmp')
temporary.write_text(json.dumps(config));temporary.chmod(0o600);temporary.replace(config_path)
subprocess.run(['rc-service','portfolio-gateway','restart'],check=True)
print('Stored credentials privately and enabled Twilio signature verification. Make a real incoming call to verify the configured webhook URL.')
