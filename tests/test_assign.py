import pytest

from banksman import assign as assign_module
from banksman.assign import Option, Part, Pick, TooComplex, assign


def part(*options, accounts=0):
    """A part whose options are resource names, or (resource, accounts) pairs."""
    return Part(
        tuple(
            Option(option) if isinstance(option, str) else Option(option[0], tuple(option[1]))
            for option in options
        ),
        accounts,
    )


def picks(*parts):
    result = assign(parts)
    return None if result is None else [(pick.resource, pick.accounts) for pick in result]


def test_each_part_takes_its_first_option_that_no_earlier_part_took():
    assert picks(part("a", "b"), part("a", "b", "c")) == [("a", ()), ("b", ())]


def test_an_earlier_part_takes_another_option_when_a_later_part_needs_its_first():
    assert picks(part("a", "b"), part("a")) == [("b", ()), ("a", ())]


def test_parts_that_cannot_all_be_met_together_get_nothing():
    assert picks(part("a"), part("a")) is None
    assert picks(part("a", "b"), part("a", "b"), part("a", "b")) is None
    assert picks(part("a"), part()) is None


def test_a_request_without_parts_is_met():
    assert assign([]) == []


def test_a_part_gets_the_accounts_on_its_resource_in_the_order_of_choice():
    assert picks(part(("h1", ["x", "y", "z"]), accounts=2)) == [("h1", ("x", "y"))]
    assert picks(part(("h1", ["x"]), ("h2", ["x", "y"]), accounts=2)) == [("h2", ("x", "y"))]
    assert picks(part(("h1", ["x"]), accounts=2)) is None


def test_an_account_goes_to_one_part_only():
    # The same account is signed in on both hosts, so only one part can get it.
    assert picks(part(("h1", ["x"]), accounts=1), part(("h2", ["x"]), accounts=1)) is None
    assert picks(part(("h1", ["x"]), accounts=1), part(("h2", ["x", "y"]), accounts=1)) == [
        ("h1", ("x",)),
        ("h2", ("y",)),
    ]


def test_an_account_on_several_hosts_goes_to_the_part_that_has_no_other():
    assert picks(part(("h1", ["x", "y"]), accounts=1), part(("h2", ["x"]), accounts=1)) == [
        ("h1", ("y",)),
        ("h2", ("x",)),
    ]


def test_a_part_without_accounts_can_take_a_host_with_accounts():
    assert picks(part(("h1", ["x"])), part(("h2", ["x"]), accounts=1)) == [
        ("h1", ()),
        ("h2", ("x",)),
    ]


def test_a_request_that_cannot_be_met_ends_quickly():
    # Seven resources for eight parts: without the matching check, the search would try every
    # order of the seven resources before it gave up.
    resources = [f"r{index}" for index in range(7)]
    assert picks(*[part(*resources) for _ in range(8)]) is None
    # Fifty hosts that share two accounts, for three parts that each need one.
    hosts = [(f"h{index}", ["x", "y"]) for index in range(50)]
    assert picks(*[part(*hosts, accounts=1) for _ in range(3)]) is None


def test_a_search_that_takes_too_long_is_an_error(monkeypatch):
    monkeypatch.setattr(assign_module, "MAX_SEARCH_SECONDS", -1)
    with pytest.raises(TooComplex, match="fewer parts"):
        assign([part("a"), part("b")])


def test_a_pick_names_its_resource_and_accounts():
    assert assign([part(("h1", ["x"]), accounts=1)]) == [Pick("h1", ("x",))]


def placed(*parts, places):
    """The picks of parts whose options that start with "cold" take a place."""
    marked = [
        Part(
            tuple(
                Option(each.resource, each.accounts, each.resource.startswith("cold"))
                for each in one.options
            ),
            one.accounts,
        )
        for one in parts
    ]
    result = assign(marked, places)
    return None if result is None else [pick.resource for pick in result]


def test_without_a_place_a_part_takes_an_option_that_needs_none():
    assert placed(part("cold-a", "b"), places=1) == ["cold-a"]
    assert placed(part("cold-a", "b"), places=0) == ["b"]
    assert placed(part("cold-a"), places=0) is None


def test_an_earlier_part_leaves_the_last_place_to_a_part_that_needs_it():
    assert placed(part("cold-a", "b"), part("cold-c"), places=1) == ["b", "cold-c"]
    assert placed(part("cold-a"), part("cold-c"), places=1) is None
    assert placed(part("cold-a"), part("cold-c"), places=2) == ["cold-a", "cold-c"]


def test_too_few_places_for_many_parts_are_found_without_a_long_search():
    parts = [part(*(f"cold-{index}" for index in range(200))) for _ in range(8)]
    assert placed(*parts, places=7) is None
