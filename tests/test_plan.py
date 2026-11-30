import random

from fake_spotify import apply
from spotify import Add, Move, Remove, plan


def ids(n, start=0):
    return [f"spotify:track:{i:022d}" for i in range(start, start + n)]


def run(current, target):
    """Plan, apply every edit with the oracle, check the result, and return the plan."""
    edits = plan(current, target)
    items = list(current)
    for edit in edits:
        after = apply(items, edit)
        if isinstance(edit, Move):
            assert after != items, f"no-op {edit}"
            assert edit.uri == items[edit.range_start], f"{edit} names another track"
        items = after
    assert items == target
    return edits


def lis_length(seq):
    best = []
    for i, x in enumerate(seq):
        best.append(1 + max((best[j] for j in range(i) if seq[j] < x), default=0))
    return max(best, default=0)


def test_identical_lists_need_no_edits():
    assert run(ids(20), ids(20)) == []


def test_one_removal_is_one_remove():
    current = ids(10)
    assert run(current, current[:4] + current[5:]) == [Remove((current[4],))]


def test_removals_go_in_batches_of_100():
    current = ids(250)
    edits = run(current, [])
    assert [len(e.uris) for e in edits] == [100, 100, 50]


def test_one_new_id_is_one_add_at_its_position():
    current = ids(500)
    new = "spotify:track:" + "n" * 22
    target = current[:205] + [new] + current[205:]
    assert run(current, target) == [Add((new,), 205)]


def test_consecutive_new_ids_share_one_add_up_to_100():
    current = ids(5)
    new = ids(230, start=100)
    edits = run(current, current[:2] + new + current[2:])
    assert [(len(e.uris), e.position) for e in edits] == [(100, 2), (100, 102), (30, 202)]


def test_new_ids_into_an_empty_playlist():
    new = ids(3)
    assert run([], new) == [Add(tuple(new), 0)]


def test_swap_of_two_neighbours_is_one_move():
    current = ids(10)
    target = current[:3] + [current[4], current[3]] + current[5:]
    assert len(run(current, target)) == 1


def test_first_track_to_the_end_is_one_move():
    current = ids(10)
    assert run(current, current[1:] + current[:1]) == [Move(0, 10, current[0])]


def test_last_track_to_the_front_is_one_move():
    current = ids(10)
    assert run(current, current[-1:] + current[:-1]) == [Move(9, 0, current[9])]


def test_mixed_case_stays_within_seven_edits():
    current = ids(30)
    removed = {current[3], current[11], current[25]}
    kept = [u for u in current if u not in removed]
    # four of the kept tracks move elsewhere
    moved = [kept[0], kept[5], kept[10], kept[20]]
    rest = [u for u in kept if u not in moved]
    target = rest[:2] + [moved[2]] + rest[2:9] + [moved[0]] + rest[9:15] + [moved[3]] + rest[15:] + [moved[1]]
    target = target[:7] + ["spotify:track:" + "a" * 22] + target[7:20] + ["spotify:track:" + "b" * 22] + target[20:]
    assert len(run(current, target)) <= 7


def random_case(seed):
    rng = random.Random(seed)
    pool = ids(80)
    current = rng.sample(pool[:60], 50)
    target = rng.sample(current, rng.randint(30, 50)) + rng.sample(pool[60:], rng.randint(0, 10))
    rng.shuffle(target)
    return current, target


def test_random_permutations_take_the_fewest_moves():
    for seed in range(200):
        current, target = random_case(seed)
        edits = run(current, target)
        index = {u: i for i, u in enumerate(target)}
        existing = [index[u] for u in current if u in index]
        assert sum(isinstance(e, Move) for e in edits) == len(existing) - lis_length(existing), seed


def test_a_track_in_both_lists_is_only_moved_so_it_keeps_its_date_added():
    for seed in range(200):
        current, target = random_case(seed)
        edits = run(current, target)
        removed = {u for e in edits if isinstance(e, Remove) for u in e.uris}
        added = {u for e in edits if isinstance(e, Add) for u in e.uris}
        assert removed == set(current) - set(target), seed
        assert added == set(target) - set(current), seed
