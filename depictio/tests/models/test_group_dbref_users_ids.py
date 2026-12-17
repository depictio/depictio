"""Groups stored with DBRef members must validate (#1560)."""

from bson import DBRef, ObjectId

from depictio.models.models.users import Group, GroupBeanie


def test_group_accepts_dbref_members():
    uid, aid = ObjectId(), ObjectId()
    group = Group(
        name="g",
        users_ids=[DBRef("users", uid), ObjectId(), str(ObjectId())],
        admin_ids=[DBRef("users", aid)],
    )
    assert group.users_ids[0] == uid
    assert group.admin_ids == [aid]
    assert all(isinstance(i, ObjectId) for i in group.users_ids)


def test_group_beanie_accepts_dbref_members():
    uid = ObjectId()
    fields = GroupBeanie.model_fields
    assert "users_ids" in fields
    group = Group.model_validate({"name": "g", "users_ids": [DBRef("users", uid)]})
    assert group.users_ids == [uid]
