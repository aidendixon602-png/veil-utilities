from types import SimpleNamespace

from cogs.roster import MAX_DESCRIPTION, _clean_config, build_roster_pages


class FakeRole:
    def __init__(self, role_id, name, members=()):
        self.id = role_id
        self.name = name
        self.members = list(members)


class FakeGuild:
    name = "Test server"

    def __init__(self, roles):
        self.roles = {role.id: role for role in roles}

    def get_role(self, role_id):
        return self.roles.get(role_id)


def member(user_id, name):
    return SimpleNamespace(id=user_id, display_name=name, mention=f"<@{user_id}>")


def test_roster_renders_ordered_sections_members_and_vacancies():
    guild = FakeGuild([
        FakeRole(10, "Owner", [member(2, "Zoe"), member(1, "Ari")]),
        FakeRole(20, "Deputy"),
    ])
    config = {
        "title": "West Command",
        "entries": [
            {"type": "section", "label": "Oversight"},
            {"type": "role", "role_id": 10, "label": "Council Chair"},
            {"type": "role", "role_id": 20, "label": "Deputy"},
        ],
    }

    page = build_roster_pages(guild, config, "!")[0]
    assert page.title == "West Command"
    assert page.description.index("Oversight") < page.description.index("Council Chair")
    assert page.description.index("<@1>") < page.description.index("<@2>")
    assert "`VACANT`" in page.description
    assert page.footer.text == "Test server · Live role membership"


def test_roster_config_sanitizes_invalid_entries_and_missing_roles():
    config = _clean_config({"title": "x" * 120, "entries": [
        {"type": "invalid"}, {"type": "role", "role_id": "bad"},
        {"type": "section", "label": "  Staff  "},
        {"type": "role", "role_id": "99", "label": " Boss "},
    ]})
    assert len(config["title"]) == 100
    assert config["entries"] == [
        {"type": "section", "label": "Staff"},
        {"type": "role", "role_id": 99, "label": "Boss"},
    ]
    page = build_roster_pages(FakeGuild([]), config)[0]
    assert "Configured roles were not found" in page.description


def test_roster_large_roles_are_split_without_exceeding_discord_description_limit():
    members = [member(i, f"User {i}") for i in range(1, 700)]
    guild = FakeGuild([FakeRole(50, "Staff", members)])
    pages = build_roster_pages(guild, {"entries": [{"type": "role", "role_id": 50}]})

    assert len(pages) > 1
    assert all(len(page.description) <= MAX_DESCRIPTION for page in pages)
    assert all("Staff" in page.description for page in pages)
    assert sum(page.description.count("<@") for page in pages) == len(members)


def test_empty_roster_contains_setup_hint():
    page = build_roster_pages(FakeGuild([]), {}, "?")[0]
    assert page.title == "West Command"
    assert "not configured" in page.description
    assert "?roster addrole" in page.footer.text
