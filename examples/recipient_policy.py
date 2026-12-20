"""Example pre-send rule. Require encryption outside one organization."""
import json
import sys


def decide(request):
    if request["event"] != "pre-send" or request["version"] != 1 or request["unavailable"]:
        return "ERROR", "Current recipients and encryption status are required."
    addresses = [address for group in request["recipients"].values() for address in group]
    external = any(address.rpartition("@")[2].casefold() != "example.invalid" for address in addresses)
    if external and request["encrypted"] is not True:
        return "BLOCK", "External recipients require S/MIME encryption."
    return "ALLOW", "Recipient requirements met."


if __name__ == "__main__":
    request = json.load(sys.stdin)
    decision, reason = decide(request)
    json.dump({"version": 1, "rule": request["rule"], "decision": decision, "reason": reason}, sys.stdout)
