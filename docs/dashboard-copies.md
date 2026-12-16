# Copies of a dashboard

Duplicating a dashboard records its source on the copy (`copied_from`: the source's
id and title). The server owns the field: a client names the source when it creates
the copy, the server checks that the source is a main tab of the same project and
writes the title itself, and no later save changes it. It is provenance, not content,
so it is not part of a dashboard version.

On a public project every visitor's copy lands in the same lists. The dashboards page
and the project page's Dashboards section therefore show, by default, **my dashboards
and the project's originals**: dashboards that are not copies, and copies owned by a
project owner or editor. Other users' copies sit behind "All users"; the control only
appears when there are some, and the choice is kept for the browser session.

A copy is marked "Copy of <source title>", linking to its source. This is display only:
permissions and the project a copy lives in are unchanged.
