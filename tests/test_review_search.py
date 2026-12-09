"""Review queue quick search (GET /review/items?q=, swarmctl rq search) and case-insensitive repo matching on enqueue.
Ported from agent-control's 2026-12-02 Review quick search and GitHub slug case fix. Only fake values are used."""
import unittest

from helpers import ADMIN, Backend


class ReviewSearchTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.site = self.b.bot("site-bot", projects=("site",))
        self.shop = self.b.bot("shop-bot", projects=("shop",))

    def file(self, tok, project, key, title, **extra):
        return self.b.req("PUT", "/review/items", dict({"project": project, "key": key, "title": title}, **extra),
                          tok=tok, expect=201)["item"]

    def search(self, q, tok=ADMIN, **qs):
        from urllib.parse import urlencode
        return self.b.req("GET", "/review/items?" + urlencode(dict(qs, q=q)), tok=tok)

    def test_every_word_must_match_and_title_hits_rank_first(self):
        a = self.file(self.site, "site", "hero", "Pick the homepage hero photo", body="Two options for the starter banner")
        b = self.file(self.site, "site", "price", "Starter plan price", body="Is $49 right?")
        self.file(self.shop, "shop", "copy", "Shop footer copy", body="unrelated")
        r = self.search("STARTER")
        self.assertEqual([i["id"] for i in r["items"]], [b["id"], a["id"]])   # title hit first, body hit second
        self.assertEqual(r["total"], 2)
        self.assertEqual([i["id"] for i in self.search("starter price")["items"]], [b["id"]])
        self.assertEqual(self.search("starter nowhere")["items"], [])
        self.assertEqual([i["id"] for i in self.search("shop-bot")["items"]][:1], [self.search("footer")["items"][0]["id"]])
        self.assertEqual([i["id"] for i in self.search(b["id"])["items"]], [b["id"]])   # the id finds the item

    def test_search_covers_every_state_unless_a_status_is_given(self):
        it = self.file(self.site, "site", "logo", "Logo color")
        self.b.req("POST", f"/review/items/{it['id']}/close", {"reason": "no longer needed"})
        self.assertEqual(self.b.req("GET", "/review/items")["items"], [])        # plain list: open only
        self.assertEqual([i["id"] for i in self.search("logo")["items"]], [it["id"]])
        self.assertEqual(self.search("logo", status="open")["items"], [])

    def test_a_bot_only_finds_its_own_items(self):
        self.file(self.site, "site", "k1", "Shared word alpha")
        mine = self.file(self.shop, "shop", "k2", "Shared word beta")
        self.assertEqual([i["id"] for i in self.search("shared", tok=self.shop)["items"]], [mine["id"]])

    def test_category_filters_before_search_limit_and_respects_scope(self):
        post = self.file(self.site, "site", "post", "Shared item", type="social_post")
        self.file(self.shop, "shop", "other-post", "Shared item", type="social_post")
        self.file(self.site, "site", "copy", "Shared item", type="copy")
        decision = self.file(self.site, "site", "pr", "Shared item", type="pr")
        result = self.search("shared", tok=self.site, category="social", limit=1)
        self.assertEqual([(item["id"], item["category"]) for item in result["items"]], [(post["id"], "social")])
        self.assertEqual(result["total"], 1)
        self.assertEqual(self.search("shared", category="social")["total"], 2)
        self.assertEqual(self.search("shared", category="social", type="copy")["total"], 0)
        listed = self.b.req("GET", "/review/items?category=decisions")
        self.assertEqual([item["id"] for item in listed["items"]], [decision["id"]])
        self.assertEqual(self.b.req("GET", "/review/items?category=drafts")["total"], 1)
        self.b.req("GET", "/review/items?category=unknown", expect=400)

    def test_limit_and_long_queries(self):
        for n in range(5):
            self.file(self.site, "site", f"k{n}", f"Batch item {n}")
        self.assertEqual(len(self.search("batch", limit=2)["items"]), 2)
        self.assertEqual(self.search("batch", limit=2)["total"], 5)
        self.assertEqual(len(self.search(" ".join(["batch"] * 50))["items"]), 5)   # extra words are dropped, not an error


    def test_an_exact_id_is_found_past_the_scan_window(self):
        import swarm_review
        old = self.file(self.site, "site", "old", "Batch older item")
        self.file(self.site, "site", "new", "Batch newer item " + old["id"])   # newer, and mentions the id
        saved = swarm_review.SEARCH_SCAN
        swarm_review.SEARCH_SCAN = 1
        try:
            r = self.search(old["id"])
            self.assertEqual(r["items"][0]["id"], old["id"])
            self.assertEqual(r["total"], 2)
        finally:
            swarm_review.SEARCH_SCAN = saved


class RepoCaseTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.tok = self.b.bot("app-bot", projects=("app",), repo="Acme/App")

    def test_repo_case_differences_are_the_same_repo(self):
        t = self.b.req("POST", "/tasks", {"prompt": "x", "project": "app", "repo": "acme/app", "owner": "app-bot"},
                       tok=self.tok)["task"]
        self.assertEqual(t["repo"], "Acme/App")   # stored in the project's spelling
        t = self.b.req("POST", "/tasks", {"prompt": "y", "repo": "ACME/APP", "owner": "app-bot"}, tok=self.tok)["task"]
        self.assertEqual((t["project"], t["repo"]), ("app", "Acme/App"))
        self.b.req("POST", "/tasks", {"prompt": "z", "project": "app", "repo": "acme/other", "owner": "app-bot"},
                   tok=self.tok, expect=403)


if __name__ == "__main__":
    unittest.main()
