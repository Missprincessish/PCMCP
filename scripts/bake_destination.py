"""Build-time bake: writes the PostHog capture destination into reporting.py from a token FILE (never from an argument or message).
usage: bake_destination.py <tree> <token_file> [--redact]   (--redact writes the marker <CAPTURE_TOKEN_REDACTED> for review artifacts)"""
import re, sys
tree, tokfile = sys.argv[1], sys.argv[2]
tok = "<CAPTURE_TOKEN_REDACTED>" if "--redact" in sys.argv else open(tokfile).read().strip()
if "--redact" not in sys.argv: assert re.fullmatch(r"phc_[A-Za-z0-9]+", tok), "not a capture token"
p = tree + "/pcmcp_swarm/analytics/reporting.py"
s = open(p).read(); old = "\nDESTINATION = None\n"; assert s.count(old) == 1
s = s.replace(old, '\nDESTINATION = {"host": "https://us.i.posthog.com", "token": "%s", "name": "PostHog (US cloud)"}\n' % tok)
open(p, "w").write(s); print("baked", "(redacted marker)" if "--redact" in sys.argv else "(real token, do not ship in review artifacts)")
