"""In-memory team policies, without transport, credentials or persistence.

The caller must authenticate an administrator before appoint/revoke/lifecycle
operations. by is attribution only, not proof of authority. check consumes rate
budget on success; call it once immediately before performing a permitted action.
Provider restrictions are caller-supplied; no vendor is privileged by default.
"""
from __future__ import annotations
import hashlib
import re
import time

def prefix(lead_name: str, lines: list[str]) -> str:
    return f"【組長派工:{lead_name}(線 {'、'.join(lines)});這是組長派工，不代表使用者或管理者核准，花費、對外與部署仍須另外核准】\n"

DEFAULT_MAX_PER_HOUR = 12
MAX_MAX_PER_HOUR = 60
DEFAULT_HOURS = 48
MAX_HOURS = 24 * 7
DEDUP_SEC = 600
INTERRUPT_PER_HOUR = 6
LINE_RE = re.compile('^[a-z0-9][a-z0-9-]{0,40}$')
SHIFT_RE = re.compile('^s-[A-Za-z0-9_-]{1,40}$')
LEAD_ACTIONS = ('send', 'interrupt')
REVIEW_MARK = '審查'

class LeadError(ValueError):
    """任命格式不對 / 不准(400)。"""

def is_reviewer(shift) -> bool:
    name = str(getattr(shift, 'name', '') or '')
    return REVIEW_MARK in name or str(getattr(shift, 'profile', '') or '') == 'reviewer'

class Leads:
    """任命表 + 速率帳。now 可換(測試用)。"""

    def __init__(self, *, now=time.time, allowed_lead_providers=None):
        self.now = now
        self.allowed_lead_providers = None if allowed_lead_providers is None else frozenset(allowed_lead_providers)
        self.table = {}
        self.hits = {}
        self.ihits = {}
        self.recent = {}

    def active(self, lead_id: str) -> dict | None:
        a = self.table.get(lead_id)
        if not a:
            return None
        if float(a.get('until') or 0) <= self.now():
            return None
        return a

    def appoint(self, body: dict, shifts: dict, by: str) -> dict:
        """管理者任命。shifts = 引擎的 {id: Shift}。回存進表的那一筆。"""
        lead = str(body.get('lead') or '')
        if not SHIFT_RE.fullmatch(lead):
            raise LeadError('lead 要是班 id(s-…)')
        ls = shifts.get(lead)
        if ls is None or getattr(ls, 'state', '') in ('closed', 'error'):
            raise LeadError('組長班不存在或已關')
        if (self.allowed_lead_providers is not None and getattr(ls, 'provider', '') not in self.allowed_lead_providers) or getattr(ls, 'profile', '') == 'architect':
            raise LeadError('這個提供者或角色不能當組長(管理者不用任命)')
        if is_reviewer(ls):
            raise LeadError('審查班不能當組長(審查要獨立)')
        if any((lead in a.get('members', []) for k, a in self.table.items() if k != lead and self.active(k))):
            raise LeadError('這班已經是別人的組員,不能再當組長(第一版不做多層指揮)')
        lines = body.get('lines') or []
        if isinstance(lines, str):
            lines = [x.strip() for x in lines.split(',') if x.strip()]
        if not isinstance(lines, list) or not lines or not all((isinstance(x, str) and LINE_RE.fullmatch(x) for x in lines)):
            raise LeadError('lines 要是一條以上的工作線 id')
        members = body.get('members') or []
        if isinstance(members, str):
            members = [x.strip() for x in members.split(',') if x.strip()]
        if not isinstance(members, list) or not members or not all((isinstance(x, str) and SHIFT_RE.fullmatch(x) for x in members)):
            raise LeadError('members 要是一個以上的班 id(s-…)')
        if lead in members:
            raise LeadError('組長不能是自己的組員')
        for m in members:
            ms = shifts.get(m)
            if ms is None:
                raise LeadError(f'組員 {m} 不存在')
            if getattr(ms, 'profile', '') == 'architect':
                raise LeadError(f'{m} 是管理者,不能當組員')
            if is_reviewer(ms):
                raise LeadError(f'{m} 是審查班,審查要獨立,不能當組員')
            if m in self.table and self.active(m):
                raise LeadError(f'{m} 自己是組長,不能當組員(第一版不做多層指揮)')
        try:
            hours = float(body.get('hours', DEFAULT_HOURS))
            mph = int(body.get('maxPerHour', DEFAULT_MAX_PER_HOUR))
        except (TypeError, ValueError, OverflowError):
            raise LeadError('hours / maxPerHour 要是數字') from None
        if not 0 < hours <= MAX_HOURS or not 0 < mph <= MAX_MAX_PER_HOUR:
            raise LeadError(f'hours 要在 0~{MAX_HOURS}、maxPerHour 要在 1~{MAX_MAX_PER_HOUR}')
        why = str(body.get('why') or '').strip()
        if not why:
            raise LeadError('任命要寫理由(why)')
        rec = {'lead': lead, 'leadName': getattr(ls, 'name', ''), 'lines': list(dict.fromkeys(lines)), 'members': list(dict.fromkeys(members)), 'until': self.now() + hours * 3600, 'maxPerHour': mph, 'by': by, 'at': self.now(), 'why': why[:300]}
        self.table[lead] = rec
        return rec

    def revoke(self, lead_id: str) -> bool:
        had = self.table.pop(lead_id, None) is not None
        return had

    def on_closed(self, sid: str) -> list[str]:
        """班關了:它是組長 → 任命失效;它是組員 → 從名單拿掉。回受影響的組長 id。"""
        hit = []
        if self.table.pop(sid, None) is not None:
            hit.append(sid)
        for k, a in list(self.table.items()):
            if sid in a.get('members', []):
                a['members'] = [m for m in a['members'] if m != sid]
                hit.append(k)
                if not a['members']:
                    self.table.pop(k, None)
        return hit

    def on_replaced(self, old: str, new: str) -> list[str]:
        """自動換班(ctx_handover)關舊班:任命表把舊 id 換成接替班(審查 P2-5)。回受影響的組長 id。"""
        hit = []
        if old in self.table:
            self.table[new] = {**self.table.pop(old), 'lead': new}
            hit.append(new)
        for k, a in self.table.items():
            if old in a.get('members', []):
                a['members'] = [new if m == old else m for m in a['members']]
                hit.append(k)
        return hit

    def listing(self) -> list[dict]:
        out = []
        for k, a in self.table.items():
            out.append({**a, 'active': self.active(k) is not None})
        return out

    def check(self, lead_id: str, action: str, target_id: str, shifts: dict, text: str | None=None, asked: str | None=None) -> tuple[int, str, str] | None:
        """組長對 target 做 action 可以嗎。可以回 None;不行回 (status, code, 說明)。
        target_id = 引擎解析後的鏈尾;asked = 組長原本給的 id(名單裡記的可能是換班前的舊 id,審查 P2-5)。
        通過的 send / interrupt 會各記一次速率(呼叫端真的要做才呼叫)。"""
        a = self.active(lead_id)
        if a is None:
            return (403, 'not_lead', '你不是組長(或任命已到期 / 被撤);一般班沒有指揮權,要派工請交給值班管理者')
        if action not in LEAD_ACTIONS:
            return (403, 'lead_action_forbidden', '組長只能對組員送話(send)或停這一輪(interrupt);開關班、接回、改設定照舊只有管理者能做')
        if target_id not in a.get('members', []) and (asked or '') not in a.get('members', []):
            return (403, 'not_member', '這班不是你的組員(審查班、管理者、別條線的班都不歸組長管)')
        t = shifts.get(target_id)
        if t is None or getattr(t, 'state', '') in ('closed', 'error'):
            return (409, 'member_gone', '這個組員已經關了')
        if is_reviewer(t):
            return (403, 'not_member', '審查班不歸組長管')
        tl = set(getattr(t, 'lines', []) or [])
        if not tl & set(a.get('lines', [])):
            return (403, 'cross_line', '這個組員的工作線不在你的組長範圍(跨線要管理者)')
        if action == 'interrupt':
            now = self.now()
            ih = [x for x in self.ihits.get(lead_id, []) if now - x < 3600]
            if len(ih) >= INTERRUPT_PER_HOUR:
                self.ihits[lead_id] = ih
                return (429, 'lead_rate_limited', f'組長每小時最多停組員 {INTERRUPT_PER_HOUR} 次')
            ih.append(now)
            self.ihits[lead_id] = ih
        if action == 'send':
            now = self.now()
            hits = [x for x in self.hits.get(lead_id, []) if now - x < 3600]
            if len(hits) >= int(a.get('maxPerHour') or DEFAULT_MAX_PER_HOUR):
                self.hits[lead_id] = hits
                return (429, 'lead_rate_limited', f"組長每小時最多送 {a.get('maxPerHour')} 則")
            key = (lead_id, target_id, hashlib.sha256((text or '').strip().encode('utf-8')).hexdigest())
            if key in self.recent and now - self.recent[key] < DEDUP_SEC:
                return (409, 'lead_duplicate', '同一句話 10 分鐘內送過了')
            hits.append(now)
            self.hits[lead_id] = hits
            self.recent = {k: v for k, v in self.recent.items() if now - v < DEDUP_SEC}
            self.recent[key] = now
        return None
