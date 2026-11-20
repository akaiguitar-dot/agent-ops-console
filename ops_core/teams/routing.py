"""In-memory report routing plans. No HTTP client, delivery or wake-up code.

fetch() is a caller-owned snapshot reader, not an engine API. A failed refresh
clears the cached mapping, so the application can fall back to its administrator.
The application must actually deliver reports and supply forwarding success.
"""
import time

REFRESH_S = 60.0
FORBID_WAKE_AFTER = 3
FORBID_WINDOW_S = 3600.0
FORWARD_KINDS = {"deliver": "交件", "wrap": "收工", "block": "卡住"}


class LeadRouter:
    def __init__(self, fetch, *, now=time.time):
        self.fetch = fetch
        self.now = now
        self._at = float("-inf")
        self._member_of = {}
        self._lines = {}
        self._forbid = {}
        self._woke = {}

    def refresh(self, force=False):
        if not force and self.now() - self._at < REFRESH_S:
            return
        self._at = self.now()
        members, lines = {}, {}
        try:
            for row in self.fetch() or []:
                if not isinstance(row, dict) or not row.get("active"):
                    continue
                lead = row.get("lead")
                if not isinstance(lead, str) or not lead:
                    continue
                if "until" in row and float(row["until"]) <= self.now():
                    continue
                if not isinstance(row.get("members"), list) or not isinstance(row.get("lines"), list):
                    continue
                if not all(isinstance(x, str) for x in row["members"] + row["lines"]):
                    continue
                lines[lead] = list(row["lines"])
                for member in row["members"]:
                    members[member] = lead
        except Exception:
            members, lines = {}, {}
        self._member_of, self._lines = members, lines

    def lead_of(self, member):
        self.refresh()
        return self._member_of.get(member)

    def forward_message(self, lead, member, name, node, text):
        head = f"【組員回報(組長線 {'、'.join(self._lines.get(lead, []))}):{name}({member})— {FORWARD_KINDS.get(node, node)}】"
        tail = "(請整合後交件；解不了就帶原文回報管理者。)"
        return head + "\n" + (text or "")[:4000] + "\n" + tail

    def route(self, member, node, *, needs_admin=False, forwarded=None):
        """Plan only. Pass forwarded=False after failed delivery to retain fallback.

        deliver/wrap/block go to the lead; explicit escalation also alerts the
        administrator. Other events stay with the administrator. No delivery
        is implied by producing this plan.
        """
        lead = self.lead_of(member) if node in FORWARD_KINDS else None
        notify = lead is None or needs_admin or forwarded is False
        return {"lead": lead, "notify_admin": bool(notify), "digest_only": bool(lead and not notify)}

    def note_forbidden(self, lead):
        now = self.now()
        hits = [t for t in self._forbid.get(lead, []) if now - t < FORBID_WINDOW_S] + [now]
        self._forbid[lead] = hits
        if len(hits) > FORBID_WAKE_AFTER and now - self._woke.get(lead, float("-inf")) >= FORBID_WINDOW_S:
            self._woke[lead] = now
            return True
        return False
