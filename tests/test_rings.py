"""Rings: coordinated applications score high; a family sharing a phone does not."""

from doctrace.rings.dna import minhash, similarity
from doctrace.rings.graph import Application, build_graph, score_clusters


def test_minhash_similarity():
    a = minhash({"tool:X", "font:Y", "method:hidden_text"})
    assert similarity(a, a) == 1.0
    assert similarity(a, minhash({"tool:Z", "font:W"})) < 0.5
    assert minhash(set()) is None


def test_ring_versus_family():
    kit = {"tool:FastFix Editor", "font:Helvetica-Oblique", "method:hidden_text"}
    ring = [Application(f"R{i}", "DSA-9", "Shree Ganesh Traders", f"D{i % 2}", 0.9, kit)
            for i in range(5)]
    family = [Application(f"F{i}", "DSA-1", f"Big Employer {i}", "D-home", 0.0) for i in range(3)]
    others = [Application(f"G{i}", "DSA-1", "Big Employer 0", f"D-g{i}", 0.0) for i in range(20)]
    clusters = score_clusters(build_graph(ring + family + others))
    top = clusters[0]
    assert set(top.members) == {a.app_id for a in ring} and top.score >= 0.5
    fam = next(c for c in clusters if "F0" in c.members)
    assert fam.score < 0.5


def test_same_tool_alone_is_not_a_ring():
    tool = {"tool:ClearEdit Pro", "method:running_balance"}
    apps = [Application(f"L{i}", f"DSA-{i}", f"Employer {i}", f"D{i}", 0.9, tool)
            for i in range(4)]
    clusters = score_clusters(build_graph(apps))
    assert clusters and clusters[0].score < 0.5


def test_new_upload_joins_the_ring_that_shares_its_kit():
    from doctrace.rings.graph import place

    kit = {"tool:FastFix Editor", "font:Helvetica-Oblique", "method:hidden_text"}
    ring = [Application(f"R{i}", "DSA-9", "Shree Ganesh Traders", f"D{i % 2}", 0.9, kit)
            for i in range(5)]
    others = [Application(f"G{i}", "DSA-1", f"Employer {i}", f"D-g{i}", 0.0) for i in range(10)]
    group, links = place(Application("NEW", "DSA-5", "Somewhere", "D-new", 0.9, kit),
                         ring + others)
    assert group is not None and {"R0", "NEW"} <= set(group.members) and group.score >= 0.5
    assert any("kit:tool:FastFix Editor" in v for _, vals in links for v in vals)
    alone, no_links = place(Application("N2", "DSA-5", "Somewhere", "D-n2", 0.0), ring + others)
    assert alone is None and no_links == []


def test_group_numbers_do_not_depend_on_input_order():
    import random

    apps = [Application(f"{ring}{i}", f"DSA-{ring}", f"Fake {ring} Traders", f"D{ring}{i % 2}",
                        0.9, {f"tool:Editor {ring}", f"font:Font {ring}", "method:hidden_text"})
            for ring in "XYZ" for i in range(5)]  # three rings with the same score
    seen = set()
    for seed in range(8):
        shuffled = apps[:]
        random.Random(seed).shuffle(shuffled)
        seen.add(tuple((c.cid, tuple(c.members)) for c in score_clusters(build_graph(shuffled))))
    assert len(seen) == 1


def test_placeholders_and_spelling_in_details():
    # "N.A." and "--" mean "nothing given": four people who typed them are not one group
    blank = [Application(f"A{i}", "N.A.", "--", "N.A.", 0.9) for i in range(4)]
    assert score_clusters(build_graph(blank)) == []
    # case, spaces, punctuation and an invisible character don't hide a shared employer
    names = ["Om Textiles", "om  textiles.", "OM-TEXTILES", "Om‍ Textiles"]
    apps = [Application(f"B{i}", "", n, f"D{i}", 0.0) for i, n in enumerate(names)]
    (group,) = score_clusters(build_graph(apps))
    assert group.size == 4 and group.shared["employer"] == ["Om Textiles"]
    # a device must match exactly, apart from case
    ids = [Application("C0", "", "", "DEV-01", 0.0), Application("C1", "", "", "DEV 01", 0.0)]
    assert score_clusters(build_graph(ids)) == []
    ids[1].device = "dev-01"
    assert len(score_clusters(build_graph(ids))) == 1


def test_one_agent_spelled_two_ways_still_counts_once():
    kit = {"tool:FastFix Editor", "font:Helvetica-Oblique"}
    spellings = ["DSA-9", "dsa 9", "Dsa9"]
    apps = [Application(f"R{i}", spellings[i % 3], "Fake Traders", f"D{i}", 0.9, kit)
            for i in range(6)]
    (group,) = score_clusters(build_graph(apps))
    assert group.parts["one_agent"] == 1.0
