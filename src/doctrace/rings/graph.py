"""Link loan applications into groups and rank the groups by how suspicious they are.

Applications are linked when they share:
  - a device,
  - a forgery kit (similar forgery DNA: the same editing tool, or two other specific traces),
  - an employer that few applicants name (large employers are too common to link on).
The loan agent (DSA) is not a link by itself, because one agent serves many honest
customers; instead, a group mostly sourced by one agent scores higher.

A group is scored on coordination (shared kit, devices, little-known employers, one
agent), scaled by how many of its documents carry warnings. Unrelated forgers who
happen to use the same popular tool share a kit but nothing else, so they stay low;
a family sharing a phone shares a device but has clean documents, so it stays low.
A scan, a file we couldn't read or one that was only re-saved by another program doesn't count
as a warning here: honest agents often pass every customer's PDF through the same tool.

Two rules keep honest people out of a ring they only brushed against. A phone used by many
applicants links two of them only if both documents look edited or something else links them.
And a clean application tied to a group by a single link is listed beside it, not counted in it.

Blank agents, employers and devices are unknown, not shared, so they never link anything.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import combinations

import networkx as nx

from doctrace.rings.dna import minhash, similarity
from doctrace.router import STEP_UP_BELOW

KIT_SIMILARITY = 0.6
SMALL_EMPLOYER = 8
# A phone named by more applicants than this belongs to a place (a cafe, a shop, an agent's
# office), so sharing it says nothing about two honest customers.
BUSY_DEVICE = 8
TIES_NEEDED = 2  # ways a clean application must be tied to a group before it counts as part of it
WARNING = 0.25  # a document whose suggested action is more than "continue"
SPECIFIC = ("tool:", "font:", "retyped:", "page:", "creator:")
# Words people type for "nothing here", once spaces and punctuation are ignored ("N.A." is "na").
BLANK = {"", "na", "none", "nil", "null", "nan", "unknown", "notgiven", "notapplicable",
         "notavailable", "notprovided", "tbd"}


def match_key(kind: str, text: str) -> str:
    """What two spellings of a detail must share to count as the same.

    Agents and employers match despite case, spaces, punctuation and look-alike letters
    ('DSA 7', 'dsa-7'). Device and application IDs must match exactly, apart from case
    and invisible characters. A detail with no letters or digits left matches nothing: "".
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    if kind in ("agent", "employer"):
        text = "".join(ch for ch in text if unicodedata.category(ch)[0] not in "PSZ")
    return " ".join(text.split())


def is_blank(text: str) -> bool:
    """True for empty text and for placeholders such as 'N/A', 'N.A.' or '--'."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold()
                    if unicodedata.category(ch)[0] not in "PSZC")
    return plain in BLANK


@dataclass
class Application:
    app_id: str
    dsa: str
    employer: str
    device: str
    risk: float
    dna: set[str] = field(default_factory=set)
    doubt_only: bool = False  # its risk comes from doubts (re-saved, a scan), not signs of editing


@dataclass
class Cluster:
    cid: int
    members: list[str]
    score: float
    parts: dict[str, float]
    shared: dict[str, list[str]]
    # clean applications tied to the group by one link only: shown, but not counted or held
    loose: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.members)


def kit_link(dna_a: set[str], dna_b: set[str], sig_a: list[int], sig_b: list[int]
             ) -> str | None:
    """Label of the forgery kit two documents share, or None.

    Same editing tool, or two other specific traces in common, and similar DNA overall.
    Documents made with different tools never share a kit, even with a font in common.
    """
    spec_a = {t for t in dna_a if t.startswith(SPECIFIC)}
    spec_b = {t for t in dna_b if t.startswith(SPECIFIC)}
    if not spec_a or not spec_b:
        return None
    tools_a = {t for t in spec_a if t.startswith("tool:")}
    tools_b = {t for t in spec_b if t.startswith("tool:")}
    if tools_a and tools_b and not tools_a & tools_b:
        return None
    same_tool, common = tools_a & tools_b, spec_a & spec_b
    if (same_tool or len(common) >= 2) and similarity(sig_a, sig_b) >= KIT_SIMILARITY:
        return sorted(same_tool)[0] if same_tool else " + ".join(sorted(common)[:2])
    return None


def build_graph(apps: list[Application], earlier: Iterable[Application] = ()) -> nx.Graph:
    """Link applications that share something telling.

    `earlier` applications aren't added. They only show which employers are large and which
    phones are busy, so that neither is misjudged just because the batch is small.
    """
    seen: Counter[tuple[str, str]] = Counter()
    for a in earlier:
        seen["employer", match_key("employer", a.employer)] += 1
        seen["device", match_key("device", a.device)] += 1
    g = nx.Graph()
    for a in apps:
        g.add_node(a.app_id, dsa=a.dsa, employer=a.employer, device=a.device, risk=a.risk,
                   dna=sorted(a.dna), warning=a.risk >= WARNING and not a.doubt_only)

    def link(a: str, b: str, kind: str, value: str) -> None:
        if g.has_edge(a, b):
            g[a][b]["kinds"].add(kind)
            g[a][b]["values"].add(f"{kind}:{value}")
        else:
            g.add_edge(a, b, kinds={kind}, values={f"{kind}:{value}"})

    # applications that share a detail, keyed so that spelling differences don't hide a link;
    # each key keeps the first spelling seen, for display
    by_device: dict[str, list[str]] = {}
    by_employer: dict[str, list[str]] = {}
    spelling: dict[tuple[str, str], str] = {}
    for a in apps:
        for kind, value, groups in (("device", a.device, by_device),
                                    ("employer", a.employer, by_employer)):
            key = match_key(kind, value)
            if key and not is_blank(value):
                groups.setdefault(key, []).append(a.app_id)
                spelling.setdefault((kind, key), value)
    busy = {key for key, ids in by_device.items() if len(ids) + seen["device", key] > BUSY_DEVICE}
    for key, ids in by_device.items():
        for x, y in combinations(ids, 2) if key not in busy else ():
            link(x, y, "device", spelling[("device", key)])
    for key, ids in by_employer.items():
        if len(ids) >= 2 and len(ids) + seen["employer", key] <= SMALL_EMPLOYER:
            for x, y in combinations(ids, 2):
                link(x, y, "employer", spelling[("employer", key)])

    sigs = {a.app_id: minhash(a.dna) for a in apps}
    marked = [a for a in apps if any(t.startswith(SPECIFIC) for t in a.dna)]
    for a, b in combinations(marked, 2):
        label = kit_link(a.dna, b.dna, sigs[a.app_id], sigs[b.app_id])
        if label:
            link(a.app_id, b.app_id, "kit", label)
    # a busy phone still counts between documents that each look edited, or are linked anyway
    edited = {a.app_id for a in apps if a.risk >= STEP_UP_BELOW and not a.doubt_only}
    for key in busy:
        for x, y in combinations(by_device[key], 2):
            if g.has_edge(x, y) or {x, y} <= edited:
                link(x, y, "device", spelling[("device", key)])
    return g


def place(new: Application, apps: list[Application]
          ) -> tuple[Cluster | None, list[tuple[str, list[str]]]]:
    """Add one new application to the others: its group (if any) and its direct links. The new
    one may be among the group's `loose` members, which the group says nothing about."""
    g = build_graph([*apps, new])
    group = next((c for c in score_clusters(g) if new.app_id in c.members + c.loose), None)
    links = [(other, sorted(g[new.app_id][other]["values"])) for other in g[new.app_id]]
    return group, sorted(links)


def _main_agent(g: nx.Graph, members: Iterable[str]) -> tuple[str, str, int]:
    """The agent behind most of these applications: (key, name as first written, how many)."""
    names: dict[str, str] = {}  # agent spellings that match count as one agent
    count: Counter[str] = Counter()
    for m in sorted(members):
        dsa = g.nodes[m]["dsa"]
        key = match_key("agent", dsa)
        if key and not is_blank(dsa):
            names.setdefault(key, dsa)
            count[key] += 1
    key, n = count.most_common(1)[0] if count else ("", 0)
    return key, names.get(key, ""), n


def _loose(g: nx.Graph, comp: set[str]) -> set[str]:
    """Clean applications held to the rest by a single tie, such as a cousin's phone.

    A ring's own clean members share several things with it: a phone, an employer, the agent.
    Removing one application can leave another with a single tie, so repeat until none is.
    """
    agent, _, n = _main_agent(g, comp)
    out: set[str] = set()
    while True:
        left = comp - out
        more = set()
        for m in left:
            kinds = set().union(*(g[m][o]["kinds"] for o in g[m] if o in left))
            ties = len(kinds) + (n >= 3 and match_key("agent", g.nodes[m]["dsa"]) == agent)
            if not g.nodes[m]["warning"] and "kit" not in kinds and ties < TIES_NEEDED:
                more.add(m)
        if not more:
            return out
        out |= more


def _groups(g: nx.Graph) -> list[tuple[set[str], set[str]]]:
    """Linked applications as (members, loose members). Without its loose members a group can
    fall into parts that had nothing else in common; each part is then judged on its own."""
    out = []
    for comp in (set(c) for c in nx.connected_components(g) if len(c) >= 2):
        loose = _loose(g, comp)
        cores = sorted((set(c) for c in nx.connected_components(g.subgraph(comp - loose))
                        if len(c) >= 2), key=lambda c: (-len(c), min(c)))
        if not cores:  # nothing but single ties: show the group as it is
            out.append((comp, set()))
        for core in cores:
            near = {m for m in loose if any(o in core for o in g[m])}
            loose -= near  # shown with one group only
            out.append((core, near))
    return out


def score_clusters(g: nx.Graph) -> list[Cluster]:
    clusters = []
    for group, loose in _groups(g):
        sub = g.subgraph(group)
        members = sorted(group)
        warnings = sum(g.nodes[m]["warning"] for m in members)
        kinds = set().union(*(d["kinds"] for _, _, d in sub.edges(data=True)))
        values = set().union(*(d["values"] for _, _, d in sub.edges(data=True)))
        _, top_dsa, top_n = _main_agent(g, members)
        parts = {
            "shared_kit": 1.0 if "kit" in kinds else 0.0,
            "shared_device": 1.0 if "device" in kinds else 0.0,
            "small_employer": 1.0 if "employer" in kinds else 0.0,
            "one_agent": top_n / len(members) if top_n >= 3 else 0.0,
            "documents_with_warnings": warnings / len(members),
        }
        coordination = (0.35 * parts["shared_kit"] + 0.25 * parts["shared_device"]
                        + 0.2 * parts["small_employer"] + 0.2 * parts["one_agent"])
        score = coordination * (0.5 + 0.5 * parts["documents_with_warnings"])
        shared: dict[str, list[str]] = {}
        for v in sorted(values):
            kind, _, value = v.partition(":")
            shared.setdefault(kind, []).append(value)
        if top_dsa:
            shared["agent"] = [f"{top_dsa} ({top_n} of {len(members)})"]
        clusters.append(Cluster(0, members, round(score, 3), parts, shared, sorted(loose)))
    # equal scores are ordered by member names, so group numbers don't depend on input order
    clusters.sort(key=lambda c: (-c.score, -c.size, c.members))
    for rank, c in enumerate(clusters):
        c.cid = rank + 1
    return clusters


def explain(c: Cluster) -> str:
    bits = []
    if c.shared.get("kit"):
        kits = ", ".join(k.removeprefix("tool:") for k in c.shared["kit"][:2])
        bits.append(f"documents made with the same forgery kit ({kits})")
    if c.shared.get("device"):
        n = len(c.shared["device"])
        bits.append(f"{n} shared device{'s' if n > 1 else ''}")
    if c.shared.get("employer"):
        bits.append(f"little-known employers in common ({', '.join(c.shared['employer'][:2])})")
    risky = round(c.parts["documents_with_warnings"] * c.size)
    head = f"{c.size} applications, {risky} with document warnings"
    agent = f"; agent {c.shared['agent'][0]}" if c.shared.get("agent") else ""
    beside = (f" {len(c.loose)} clean application(s) share one thing with the group and aren't "
              "counted in it." if c.loose else "")
    return f"{head}; linked by " + "; ".join(bits) + agent + "." + beside
