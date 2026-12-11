import re

from django.core.exceptions import ValidationError
from django.test import TransactionTestCase
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from blog.templatetags.entry_tags import (
    do_typography_string,
    first_three_paragraphs,
    typography,
    xhtml,
)
from blog.templatetags.tag_cloud import _tag_cloud_helper
from .factories import (
    EntryFactory,
    BlogmarkFactory,
    QuotationFactory,
    NoteFactory,
    BeatFactory,
    CommentBeatFactory,
    SponsorMessageFactory,
)
from guides.factories import ChapterFactory, GuideFactory, GuideSectionFactory
from blog.models import LiveUpdate, Tag, PreviousTagName, TagMerge
from guides.models import ChapterChange, GuideSection
from django.utils import timezone
import datetime
from datetime import timedelta
import json
import xml.etree.ElementTree as ET


class HomepageWeightedBudgetTests(TransactionTestCase):
    """Tests for the weighted-budget homepage logic.

    Weight rules:
      - Beat with no note: 0.2
      - Beat with note: 0.8
      - Everything else (non-beat): 1.0

    Total budget: 30.0
    """

    def _homepage_items(self):
        response = self.client.get("/")
        return response.context["items"]

    def test_bare_beats_cost_0_2(self):
        """With budget=30, we can fit 30 entries + many bare beats (0.2 each).

        Create 30 entries and 20 bare beats, all more recent than the entries.
        All 20 bare beats cost 20*0.2 = 4.0, plus 26 entries = 30.0.
        So we expect all 20 beats + 26 entries = 46 items.
        """
        base = timezone.now() - timedelta(days=100)
        for i in range(30):
            EntryFactory(created=base + timedelta(hours=i))
        for i in range(20):
            BeatFactory(
                created=base + timedelta(days=1, hours=i),
                commentary="",
                note="",
            )
        items = self._homepage_items()
        beats = [i for i in items if i["type"] == "beat"]
        entries = [i for i in items if i["type"] == "entry"]
        self.assertEqual(len(beats), 20)
        self.assertEqual(len(entries), 26)

    def test_beats_with_note_cost_0_8(self):
        """Beats with a note cost 0.8 each.

        Create 10 beats-with-note (cost 8.0) and 30 entries (cost 30.0).
        Budget is 30.0: 10 beats (8.0) + 22 entries (22.0) = 30.0.
        """
        base = timezone.now() - timedelta(days=100)
        for i in range(30):
            EntryFactory(created=base + timedelta(hours=i))
        for i in range(10):
            BeatFactory(
                created=base + timedelta(days=1, hours=i),
                note="A longer note here",
            )
        items = self._homepage_items()
        beats = [i for i in items if i["type"] == "beat"]
        entries = [i for i in items if i["type"] == "entry"]
        self.assertEqual(len(beats), 10)
        self.assertEqual(len(entries), 22)

    def test_non_beat_types_always_cost_1_0(self):
        """Blogmarks, quotations, notes all cost 1.0.

        Create 35 blogmarks; only 30 should appear.
        """
        base = timezone.now() - timedelta(days=100)
        for i in range(35):
            BlogmarkFactory(created=base + timedelta(hours=i))
        items = self._homepage_items()
        self.assertEqual(len(items), 30)

    def test_bare_beats_do_not_crowd_out_entries(self):
        """Even with a flood of bare beats, entries still appear.

        Create 100 bare beats (all most recent) and 5 entries (older).
        100 bare beats = 20.0 weight, 5 entries = 5.0, total 25.0 < 30.
        All 105 items should appear since they fit within budget.
        """
        base = timezone.now() - timedelta(days=100)
        for i in range(5):
            EntryFactory(created=base + timedelta(hours=i))
        for i in range(100):
            BeatFactory(
                created=base + timedelta(days=1, hours=i),
                commentary="",
                note="",
            )
        items = self._homepage_items()
        entries = [i for i in items if i["type"] == "entry"]
        beats = [i for i in items if i["type"] == "beat"]
        self.assertEqual(len(entries), 5)
        self.assertEqual(len(beats), 100)

    def test_mixed_beat_weights(self):
        """Mix of bare and note beats with entries.

        Create (most recent first):
          5 bare beats  = 5 * 0.2 = 1.0
          5 note beats  = 5 * 0.8 = 4.0
          30 entries    = 30 * 1.0 = 30.0
        Total available weight = 35.0, budget = 30.0.
        Walking newest-first:
          5 bare (1.0) + 5 note (4.0) = 5.0
          Then 25 entries fit (25.0), total = 30.0.
        """
        base = timezone.now() - timedelta(days=100)
        for i in range(30):
            EntryFactory(created=base + timedelta(hours=i))
        for i in range(5):
            BeatFactory(
                created=base + timedelta(days=1, hours=i),
                note="Has a note",
            )
        for i in range(5):
            BeatFactory(
                created=base + timedelta(days=2, hours=i),
                note="",
            )
        items = self._homepage_items()
        beats = [i for i in items if i["type"] == "beat"]
        entries = [i for i in items if i["type"] == "entry"]
        self.assertEqual(len(beats), 10)
        self.assertEqual(len(entries), 25)


class BlogTests(TransactionTestCase):
    def test_homepage(self):
        db_entries = [
            EntryFactory(),
            EntryFactory(),
            EntryFactory(),
        ]
        BlogmarkFactory()
        QuotationFactory()
        NoteFactory()
        response = self.client.get("/")
        entries = response.context["entries"]
        self.assertEqual(
            [e.pk for e in entries],
            [e.pk for e in sorted(db_entries, key=lambda e: e.created, reverse=True)],
        )

    def test_django_header_plugin(self):
        response = self.client.get("/")
        self.assertIn("Django-Composition", response)

    def test_other_pages(self):
        entry = EntryFactory()
        blogmark = BlogmarkFactory()
        quotation = QuotationFactory()
        note = NoteFactory()
        for path in (
            "/",
            "/{}/".format(entry.created.year),
            entry.get_absolute_url(),
            blogmark.get_absolute_url(),
            quotation.get_absolute_url(),
            note.get_absolute_url(),
            "/{}/".format(entry.created.year),
            "/atom/everything/",
        ):
            response = self.client.get(path)
            assert response.status_code == 200

    def test_entry(self):
        entry = EntryFactory()
        response = self.client.get(entry.get_absolute_url())
        self.assertTemplateUsed(response, "entry.html")
        self.assertEqual(response.context["entry"].pk, entry.pk)

    def test_blogmark(self):
        blogmark = BlogmarkFactory()
        response = self.client.get(blogmark.get_absolute_url())
        self.assertTemplateUsed(response, "blogmark.html")
        self.assertEqual(response.context["blogmark"].pk, blogmark.pk)

    def test_quotation(self):
        quotation = QuotationFactory()
        response = self.client.get(quotation.get_absolute_url())
        self.assertTemplateUsed(response, "quotation.html")
        self.assertEqual(response.context["quotation"].pk, quotation.pk)

    def test_note(self):
        note = NoteFactory()
        response = self.client.get(note.get_absolute_url())
        self.assertTemplateUsed(response, "note.html")
        self.assertEqual(response.context["note"].pk, note.pk)

    def test_cache_header_for_old_content(self):
        old_date = timezone.now() - datetime.timedelta(days=181)
        entry = EntryFactory(created=old_date)
        response = self.client.get(entry.get_absolute_url())
        assert response.headers["cache-control"] == "s-maxage=%d" % (24 * 60 * 60)

    def test_no_cache_header_for_recent_content(self):
        recent_entry = EntryFactory(created=timezone.now())
        response = self.client.get(recent_entry.get_absolute_url())
        assert "cache-control" not in response.headers

    def test_archive_year(self):
        quotation = QuotationFactory()
        response = self.client.get("/{}/".format(quotation.created.year))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "archive_year.html")

    def test_markup(self):
        entry = EntryFactory(
            title="Hello & goodbye",
            body="<p>First paragraph</p><p>Second paragraph</p>",
        )
        response = self.client.get(entry.get_absolute_url())
        self.assertContains(
            response,
            """
            <h2>Hello &amp; goodbye</h2>
        """,
            html=True,
        )
        self.assertContains(
            response,
            """
            <p>First paragraph</p><p>Second paragraph</p>
        """.strip(),
        )

    def test_update_blogmark_runs_commit_hooks(self):
        # This was throwing errors on upgrade Django 2.2 to 2.2.1
        blogmark = BlogmarkFactory()
        assert blogmark.pk
        blogmark.commentary = "hello there"
        blogmark.save()

    def test_do_typography_string(self):
        for input, expected in (
            ("Hello, world", "Hello, world"),
            ('Hello, "world"!', "Hello, “world”!"),
            ("Hello, world's!", "Hello, world’s!"),
            ('Hello, <"world"!', "Hello, <“world”!"),
            # Do not do these ones:
            ('Hello, <"world">!', 'Hello, <"world">!'),
            ("Hello, <'world'>!", "Hello, <'world'>!"),
            # This caused a recursion error at one point
            (
                """Should you pin your library's dependencies using "click>=7,<8" or "click~=7.0"? Henry Schreiner's short answer is no, and his long answer is an exhaustive essay covering every conceivable aspect of this thorny Python packaging problem.""",
                'Should you pin your library\'s dependencies using "click>=7,<8" or "click~=7.0"? Henry Schreiner\'s short answer is no, and his long answer is an exhaustive essay covering every conceivable aspect of this thorny Python packaging problem.',
            ),
        ):
            self.assertEqual(do_typography_string(input), expected)

    def test_typography_skips_script_tags(self):
        input_html = """<p>He said "hello" and it's nice</p><script>var x = "don't touch";</script><p>"more" text</p>"""
        result = str(typography(xhtml(input_html)))
        # Quotes in <p> tags should be converted to curly quotes
        self.assertIn("\u201chello\u201d", result)  # curly double quotes in prose
        self.assertIn("it\u2019s", result)  # curly single quote in prose
        # Content inside <script> should be untouched
        self.assertIn("""var x = "don't touch";""", result)

    def test_script_preserves_special_characters(self):
        input_html = """<script>console.log(years.map(y => y * 100))</script>"""
        result = str(typography(xhtml(input_html)))
        self.assertIn("y => y * 100", result)
        self.assertNotIn("&gt;", result)
        self.assertNotIn("&lt;", result)
        self.assertNotIn("&amp;", result)

    def test_script_preserves_ampersands(self):
        # In valid XHTML, ampersands in script tags are &amp;
        input_html = (
            """<p>"hello"</p><script>if (a &amp;&amp; b) { c &amp;= d; }</script>"""
        )
        result = str(typography(xhtml(input_html)))
        self.assertIn("a && b", result)
        self.assertIn("c &= d", result)

    def test_typography_skips_style_tags(self):
        input_html = """<p>"hello"</p><style>content: "don't change"</style>"""
        result = str(typography(xhtml(input_html)))
        self.assertIn("\u201chello\u201d", result)  # curly quotes in prose
        self.assertIn("""content: "don't change\"""", result)

    def test_rename_tag_creates_previous_tag_name(self):
        tag = Tag.objects.create(tag="old-name")
        tag.entry_set.create(
            title="Test entry",
            body="Test entry body",
            created="2020-01-01T00:00:00+00:00",
        )
        assert self.client.get("/tags/old-name/").status_code == 200
        assert self.client.get("/tags/new-name/").status_code == 404
        tag.rename_tag("new-name")
        self.assertEqual(tag.tag, "new-name")
        previous_tag_name = PreviousTagName.objects.get(tag=tag)
        self.assertEqual(previous_tag_name.previous_name, "old-name")
        assert self.client.get("/tags/old-name/").status_code == 301
        assert self.client.get("/tags/new-name/").status_code == 200

    def test_tag_with_hyphen(self):
        tag = Tag.objects.create(tag="tag-with-hyphen")
        self.assertEqual(tag.tag, "tag-with-hyphen")

    def test_tag_cloud_formats_large_counts(self):
        context = _tag_cloud_helper(["sqlite"] * 1000 + ["python"])
        rendered = "".join(str(tag) for tag in context["tags"])
        self.assertIn('title="1,000 items"', rendered)
        self.assertIn("<span>1,000</span>", rendered)

    def test_draft_items_not_displayed(self):
        draft_entry = EntryFactory(is_draft=True, title="draftentry")
        draft_blogmark = BlogmarkFactory(is_draft=True, link_title="draftblogmark")
        draft_quotation = QuotationFactory(is_draft=True, source="draftquotation")
        draft_note = NoteFactory(is_draft=True, body="draftnote")
        testing = Tag.objects.get_or_create(tag="testing")[0]

        live_entry = EntryFactory(title="publishedentry", created=draft_entry.created)
        live_blogmark = BlogmarkFactory(
            link_title="publishedblogmark", created=draft_blogmark.created
        )
        live_quotation = QuotationFactory(
            source="publishedquotation", created=draft_quotation.created
        )
        live_note = NoteFactory(body="publishednote", created=draft_note.created)

        for obj in (
            draft_entry,
            draft_blogmark,
            draft_quotation,
            draft_note,
            live_entry,
            live_blogmark,
            live_quotation,
            live_note,
        ):
            obj.tags.add(testing)

        paths = (
            "/",  # Homepage
            "/{}/".format(draft_entry.created.year),
            "/{}/{}/".format(
                draft_entry.created.year, draft_entry.created.strftime("%b")
            ),
            "/{}/{}/{}/".format(
                draft_entry.created.year,
                draft_entry.created.strftime("%b"),
                draft_entry.created.day,
            ),
            "/search/?q=testing",
            "/tags/testing/",
            live_entry.get_absolute_url(),
        )

        counts = json.loads(self.client.get("/tags-autocomplete/?q=testing").content)
        assert counts == {
            "tags": [
                {
                    "id": testing.id,
                    "tag": "testing",
                    "description": "",
                    "total_entry": 1,
                    "total_blogmark": 1,
                    "total_quotation": 1,
                    "total_note": 1,
                    "total_beat": 0,
                    "is_exact_match": 1,
                    "count": 4,
                }
            ]
        }

        for path in paths:
            response = self.client.get(path)
            self.assertNotContains(response, "draftentry")

        robots_fragment = '<meta name="robots" content="noindex">'
        draft_warning_fragment = "This is a draft post"

        for obj in (draft_entry, draft_blogmark, draft_quotation, draft_note):
            response2 = self.client.get(obj.get_absolute_url())
            self.assertContains(response2, robots_fragment)
            self.assertContains(response2, draft_warning_fragment)
            assert (
                response2.headers["cache-control"]
                == "private, no-cache, no-store, must-revalidate"
            )

            # Publish it
            obj.is_draft = False
            obj.save()

            response3 = self.client.get(obj.get_absolute_url())
            self.assertNotContains(response3, robots_fragment)
            self.assertNotContains(response3, draft_warning_fragment)
            assert "cache-control" not in response3.headers

        counts2 = json.loads(self.client.get("/tags-autocomplete/?q=testing").content)
        assert counts2 == {
            "tags": [
                {
                    "id": testing.id,
                    "tag": "testing",
                    "description": "",
                    "total_entry": 2,
                    "total_blogmark": 2,
                    "total_quotation": 2,
                    "total_note": 2,
                    "total_beat": 0,
                    "is_exact_match": 1,
                    "count": 8,
                }
            ]
        }

        for path in paths:
            response4 = self.client.get(path)
            self.assertContains(response4, "draftentry")

    def test_draft_items_not_in_feeds(self):
        draft_entry = EntryFactory(is_draft=True, title="draftentry")
        draft_blogmark = BlogmarkFactory(is_draft=True, link_title="draftblogmark")
        draft_quotation = QuotationFactory(is_draft=True, source="draftquotation")

        response1 = self.client.get("/atom/entries/")
        self.assertNotContains(response1, draft_entry.title)

        response2 = self.client.get("/atom/links/")
        self.assertNotContains(response2, draft_blogmark.link_title)

        response3 = self.client.get("/atom/everything/")
        self.assertNotContains(response3, draft_entry.title)
        self.assertNotContains(response3, draft_blogmark.link_title)
        self.assertNotContains(response3, draft_quotation.source)

        # Change draft status and check they show up
        draft_entry.is_draft = False
        draft_entry.save()

        draft_blogmark.is_draft = False
        draft_blogmark.save()

        draft_quotation.is_draft = False
        draft_quotation.save()

        response4 = self.client.get("/atom/entries/")
        self.assertContains(response4, draft_entry.title)

        response5 = self.client.get("/atom/links/")
        self.assertContains(response5, draft_blogmark.link_title)

        response6 = self.client.get("/atom/everything/")
        self.assertContains(response6, draft_entry.title)
        self.assertContains(response6, draft_blogmark.link_title)
        self.assertContains(response6, draft_quotation.source)

    def test_entries_feed_includes_subscribe_note(self):
        EntryFactory()
        response = self.client.get("/atom/entries/")
        self.assertIn(
            "You are only seeing the",
            response.content.decode(),
        )

    def test_atom_feed_links_have_no_tracking_fragments(self):
        EntryFactory()
        for path in ("/atom/entries/", "/atom/everything/"):
            response = self.client.get(path)
            self.assertNotContains(response, "#atom-")

    def test_og_description_strips_markdown(self):
        blogmark = BlogmarkFactory(
            commentary="This **has** *markdown*", use_markdown=True
        )
        response = self.client.get(blogmark.get_absolute_url())
        self.assertContains(
            response,
            '<meta property="og:description" content="This has markdown"',
            html=False,
        )

        note = NoteFactory(body="A note with **bold** text")
        response2 = self.client.get(note.get_absolute_url())
        self.assertContains(
            response2,
            '<meta property="og:description" content="A note with bold text"',
            html=False,
        )

    def test_og_description_escapes_quotes(self):
        blogmark = BlogmarkFactory(
            commentary='Fun new "live music model" release', use_markdown=True
        )
        response = self.client.get(blogmark.get_absolute_url())
        self.assertContains(
            response,
            '<meta property="og:description" content="Fun new &quot;live music model&quot; release"',
            html=False,
        )

    def test_blogmark_title_used_for_page_and_feed(self):
        blogmark_with_title = BlogmarkFactory(
            link_title="Link Title", title="Custom Title"
        )
        blogmark_without_title = BlogmarkFactory(link_title="Another Link")

        # Page title uses custom title if provided
        response = self.client.get(blogmark_with_title.get_absolute_url())
        self.assertContains(response, "<title>Custom Title</title>", html=False)

        response2 = self.client.get(blogmark_without_title.get_absolute_url())
        self.assertContains(response2, "<title>Another Link</title>", html=False)

        # Atom feeds use title if present otherwise link_title
        feed_response = self.client.get("/atom/links/")
        root = ET.fromstring(feed_response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        titles = [e.find("atom:title", ns).text for e in root.findall("atom:entry", ns)]
        self.assertIn("Custom Title", titles)
        self.assertIn("Another Link", titles)
        self.assertNotIn("Link Title", titles)

        feed_response2 = self.client.get("/atom/everything/")
        root2 = ET.fromstring(feed_response2.content)
        titles2 = [
            e.find("atom:title", ns).text for e in root2.findall("atom:entry", ns)
        ]
        self.assertIn("Custom Title", titles2)
        self.assertIn("Another Link", titles2)
        self.assertNotIn("Link Title", titles2)

    def test_og_description_escapes_quotes_entry(self):
        entry = EntryFactory(body='<p>Entry with "quotes" in it</p>')
        response = self.client.get(entry.get_absolute_url())
        self.assertContains(
            response,
            '<meta property="og:description" content="Entry with “quotes” in it"',
            html=False,
        )

    def test_og_description_escapes_quotes_note(self):
        note = NoteFactory(body='Note with "quotes" inside')
        response = self.client.get(note.get_absolute_url())
        self.assertContains(
            response,
            '<meta property="og:description" content="Note with &quot;quotes&quot; inside"',
            html=False,
        )

    def test_og_description_escapes_quotes_quotation(self):
        quotation = QuotationFactory(quotation='A "quoted" statement', source="Someone")
        response = self.client.get(quotation.get_absolute_url())
        self.assertContains(
            response,
            '<meta property="og:description" content="A &quot;quoted&quot; statement"',
            html=False,
        )

    def test_og_description_escapes_quotes_tag_page(self):
        tag = Tag.objects.create(tag="test", description='Tag with "quotes"')
        entry = EntryFactory()
        entry.tags.add(tag)
        response = self.client.get("/tags/test/")
        self.assertContains(
            response,
            '<meta property="og:description" content="1 posts tagged ‘test’. Tag with &quot;quotes&quot;"',
            html=False,
        )

    def test_tag_page_paginates_mixed_items_by_created(self):
        tag = Tag.objects.create(tag="mixed")
        base = timezone.now()
        entry = EntryFactory(title="Old Entry", created=base)
        quotation = QuotationFactory(
            source="Middle Quote", created=base + timedelta(days=1)
        )
        blogmark = BlogmarkFactory(
            link_title="Newest Blogmark", created=base + timedelta(days=2)
        )
        for obj in (entry, quotation, blogmark):
            obj.tags.add(tag)

        response = self.client.get("/tags/mixed/?size=2")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 3)
        self.assertEqual(
            [(item["type"], item["obj"].pk) for item in response.context["items"]],
            [("blogmark", blogmark.pk), ("quotation", quotation.pk)],
        )

        response = self.client.get("/tags/mixed/?size=2&page=2")
        self.assertEqual(
            [(item["type"], item["obj"].pk) for item in response.context["items"]],
            [("entry", entry.pk)],
        )

    def test_tag_page_intersects_multiple_tags(self):
        python = Tag.objects.create(tag="python")
        django = Tag.objects.create(tag="django")
        matching = EntryFactory(title="Tagged with both")
        matching.tags.add(python, django)
        not_matching = EntryFactory(title="Only Python")
        not_matching.tags.add(python)

        response = self.client.get("/tags/python+django/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(item["type"], item["obj"].pk) for item in response.context["items"]],
            [("entry", matching.pk)],
        )

    def test_top_tags_page(self):
        for i in range(1, 12):
            tag = Tag.objects.create(tag=f"tag{i}")
            for j in range(i):
                entry = EntryFactory(title=f"Entry{i}-{j}")
                entry.tags.add(tag)
        response = self.client.get("/top-tags/")
        assert response.status_code == 200
        tags_info = response.context["tags_info"]
        self.assertEqual(len(tags_info), 10)
        self.assertEqual(tags_info[0]["tag"].tag, "tag11")
        self.assertFalse(any(info["tag"].tag == "tag1" for info in tags_info))
        latest = Tag.objects.get(tag="tag11").entry_set.order_by("-created")[0].title
        self.assertContains(response, latest)

    def test_search_title_displays_full_month_name(self):
        tag = Tag.objects.create(tag="llm-release")
        entry = EntryFactory(
            created=datetime.datetime(2025, 7, 1, tzinfo=datetime.timezone.utc)
        )
        entry.tags.add(tag)
        response = self.client.get("/search/?tag=llm-release&year=2025&month=7")
        self.assertContains(
            response,
            "Posts tagged llm-release in July, 2025",
        )

    def test_search_exclude_tag_shows_results(self):
        tag = Tag.objects.create(tag="ai")
        tagged = EntryFactory(title="Entry tagged with ai")
        tagged.tags.add(tag)
        untagged = EntryFactory(title="Entry without that tag")
        response = self.client.get("/search/?exclude.tag=ai")
        self.assertEqual(response.status_code, 200)
        results = [(r["type"], r["obj"].pk) for r in response.context["results"]]
        self.assertIn(("entry", untagged.pk), results)
        self.assertNotIn(("entry", tagged.pk), results)
        self.assertEqual(response.context["sort"], "date")
        self.assertContains(response, "Entry without that tag")
        self.assertContains(response, "Posts excluding ai")

    def test_quotations_feed(self):
        quotation = QuotationFactory(source="Test Source")
        response = self.client.get("/atom/quotations/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/xml", response["Content-Type"])
        self.assertContains(response, "Quotations")
        self.assertContains(response, "Test Source")

    def test_notes_feed(self):
        note = NoteFactory(body="Test note body content")
        response = self.client.get("/atom/notes/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/xml", response["Content-Type"])
        self.assertContains(response, "Notes")
        self.assertContains(response, "Test note body content")

    def test_everything_but_beats_feed(self):
        EntryFactory(title="Feed entry")
        BlogmarkFactory(title="Feed blogmark", link_title="Ignored link title")
        QuotationFactory(source="Feed quotation source")
        NoteFactory(title="Feed note", body="Feed note body")
        ChapterFactory(title="Feed chapter")
        BeatFactory(title="Feed beat", note="A beat with enough substance for feeds")

        response = self.client.get("/atom/everything-but-beats/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("application/xml", response["Content-Type"])
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        titles = [e.find("atom:title", ns).text for e in root.findall("atom:entry", ns)]
        self.assertIn("Feed entry", titles)
        self.assertIn("Feed blogmark", titles)
        self.assertIn("Quoting Feed quotation source", titles)
        self.assertIn("Feed note", titles)
        self.assertIn("Feed chapter", titles)
        self.assertNotIn("Feed beat", titles)

    def test_about_page_documents_everything_but_beats_feed(self):
        response = self.client.get("/about/")

        self.assertContains(
            response, "https://simonwillison.net/atom/everything-but-beats/"
        )
        self.assertContains(
            response,
            '<a href="https://simonwillison.net/2026/Feb/20/beats/">beats</a>',
            html=False,
        )

    def test_draft_items_not_in_quotations_feed(self):
        draft_quotation = QuotationFactory(is_draft=True, source="draftquotationsource")
        response = self.client.get("/atom/quotations/")
        self.assertNotContains(response, "draftquotationsource")
        draft_quotation.is_draft = False
        draft_quotation.save()
        response2 = self.client.get("/atom/quotations/")
        self.assertContains(response2, "draftquotationsource")

    def test_draft_items_not_in_notes_feed(self):
        draft_note = NoteFactory(is_draft=True, body="draftnotebody")
        response = self.client.get("/atom/notes/")
        self.assertNotContains(response, "draftnotebody")
        draft_note.is_draft = False
        draft_note.save()
        response2 = self.client.get("/atom/notes/")
        self.assertContains(response2, "draftnotebody")

    def test_quotations_feed_has_cors_and_cache_headers(self):
        QuotationFactory()
        response = self.client.get("/atom/quotations/")
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")
        self.assertIn("s-maxage", response["Cache-Control"])

    def test_notes_feed_has_cors_and_cache_headers(self):
        NoteFactory()
        response = self.client.get("/atom/notes/")
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")
        self.assertIn("s-maxage", response["Cache-Control"])

    def test_archive_month_shows_search_and_counts(self):
        created = datetime.datetime(2025, 7, 1, tzinfo=datetime.timezone.utc)
        EntryFactory(created=created)
        EntryFactory(created=created)
        BlogmarkFactory(created=created)
        QuotationFactory(created=created)
        response = self.client.get("/2025/Jul/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<input type="hidden" name="year" value="2025">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="month" value="7">',
        )
        self.assertContains(response, "4 posts:")
        self.assertContains(response, ">2 entries</a>")
        self.assertContains(response, ">1 link</a>")
        self.assertContains(response, ">1 quote</a>")
        self.assertContains(
            response,
            "/search/?type=entry&year=2025&month=7",
        )
        self.assertContains(
            response,
            "/search/?type=blogmark&year=2025&month=7",
        )
        self.assertContains(
            response,
            "/search/?type=quotation&year=2025&month=7",
        )
        # The summary line (e.g. "4 posts: 2 entries, 1 link, 1 quote")
        # should not mention notes since none were created.
        soup = response.content.decode()
        summary_match = re.search(r"(\d+ posts?:.*?)</p>", soup, re.DOTALL)
        self.assertIsNotNone(summary_match)
        self.assertNotIn("note", summary_match.group(1))

    def test_archive_month_includes_notes(self):
        created = datetime.datetime(2025, 7, 1, tzinfo=datetime.timezone.utc)
        # Add an entry outside July 2025 so the calendar works
        EntryFactory(
            created=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        )
        NoteFactory(created=created)
        QuotationFactory(created=created)
        BlogmarkFactory(created=created)
        response = self.client.get("/2025/Jul/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "3 posts:")
        self.assertContains(response, ">1 note</a>")
        self.assertContains(
            response,
            "/search/?type=note&year=2025&month=7",
        )

    def test_archive_day_navigation_links(self):
        """Day archive page shows previous/next day navigation links."""
        EntryFactory(
            created=datetime.datetime(2024, 12, 20, 12, 0, tzinfo=datetime.timezone.utc)
        )
        EntryFactory(
            created=datetime.datetime(2024, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)
        )
        EntryFactory(
            created=datetime.datetime(2024, 12, 25, 12, 0, tzinfo=datetime.timezone.utc)
        )

        # Middle day: should have both previous and next
        response = self.client.get("/2024/Dec/22/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/2024/Dec/20/")
        self.assertContains(response, "Friday, 20th December 2024")
        self.assertContains(response, "/2024/Dec/25/")
        self.assertContains(response, "Wednesday, 25th December 2024")

        # First day: should have next but no previous
        response = self.client.get("/2024/Dec/20/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/2024/Dec/22/")
        self.assertNotContains(response, "&larr;")

        # Last day: should have previous but no next
        response = self.client.get("/2024/Dec/25/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/2024/Dec/22/")
        self.assertNotContains(response, "&rarr;")

    def test_archive_day_navigation_across_months(self):
        """Day navigation works across month boundaries."""
        EntryFactory(
            created=datetime.datetime(2024, 11, 30, 12, 0, tzinfo=datetime.timezone.utc)
        )
        EntryFactory(
            created=datetime.datetime(2024, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)
        )

        response = self.client.get("/2024/Dec/1/")
        self.assertContains(response, "/2024/Nov/30/")
        self.assertContains(response, "Saturday, 30th November 2024")

    def test_archive_day_navigation_skips_draft_only_days(self):
        """Navigation should skip days that only have draft content."""
        EntryFactory(
            created=datetime.datetime(2024, 12, 20, 12, 0, tzinfo=datetime.timezone.utc)
        )
        EntryFactory(
            created=datetime.datetime(
                2024, 12, 21, 12, 0, tzinfo=datetime.timezone.utc
            ),
            is_draft=True,
        )
        EntryFactory(
            created=datetime.datetime(2024, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)
        )

        response = self.client.get("/2024/Dec/22/")
        self.assertContains(response, "/2024/Dec/20/")
        self.assertNotContains(response, "/2024/Dec/21/")

    def test_archive_day_navigation_across_model_types(self):
        """Navigation finds adjacent days across different content types."""
        BlogmarkFactory(
            created=datetime.datetime(2024, 12, 18, 12, 0, tzinfo=datetime.timezone.utc)
        )
        EntryFactory(
            created=datetime.datetime(2024, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)
        )
        NoteFactory(
            created=datetime.datetime(2024, 12, 28, 12, 0, tzinfo=datetime.timezone.utc)
        )

        response = self.client.get("/2024/Dec/22/")
        self.assertContains(response, "/2024/Dec/18/")
        self.assertContains(response, "/2024/Dec/28/")


class TypeListingTests(TransactionTestCase):
    def test_entries_page(self):
        entry = EntryFactory()
        BlogmarkFactory()
        response = self.client.get("/entries/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Entries")
        self.assertEqual(response.context["selected"]["type"], "entry")
        self.assertTrue(response.context["fixed_type"])

    def test_blogmarks_page(self):
        BlogmarkFactory()
        EntryFactory()
        response = self.client.get("/blogmarks/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Blogmarks")
        self.assertEqual(response.context["selected"]["type"], "blogmark")

    def test_quotations_page(self):
        QuotationFactory()
        response = self.client.get("/quotations/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Quotations")
        self.assertEqual(response.context["selected"]["type"], "quotation")

    def test_notes_page(self):
        NoteFactory()
        response = self.client.get("/notes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Notes")
        self.assertEqual(response.context["selected"]["type"], "note")

    def test_pagination(self):
        for _ in range(35):
            EntryFactory()
        response = self.client.get("/entries/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["results"]), 30)
        response2 = self.client.get("/entries/?page=2")
        self.assertEqual(response2.status_code, 200)
        self.assertEqual(len(response2.context["results"]), 5)

    def test_search_within_type(self):
        EntryFactory(title="Unique findable title")
        EntryFactory(title="Other entry")
        response = self.client.get("/entries/?q=findable")
        self.assertEqual(response.status_code, 200)

    def test_tag_filtering(self):
        tag = Tag.objects.create(tag="test-listing")
        entry = EntryFactory()
        entry.tags.add(tag)
        EntryFactory()  # no tag
        response = self.client.get("/entries/?tag=test-listing")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 1)

    def test_type_facet_hidden(self):
        EntryFactory()
        response = self.client.get("/entries/")
        self.assertNotContains(response, 'id="facet-types"')

    def test_type_pill_hidden(self):
        EntryFactory()
        response = self.client.get("/entries/")
        self.assertNotContains(response, "Type: entry")

    def test_pagination_no_type_in_query_string(self):
        for _ in range(35):
            EntryFactory()
        response = self.client.get("/entries/")
        self.assertContains(response, "?page=2")
        # Pagination links should not include type=entry
        self.assertNotContains(response, "?type=entry&amp;page=")
        self.assertNotContains(response, "?page=2&amp;type=entry")

    def test_form_action_points_to_search(self):
        EntryFactory()
        response = self.client.get("/entries/")
        self.assertContains(response, 'action="/search/"')

    def test_year_facet_links_to_search(self):
        EntryFactory()
        response = self.client.get("/entries/")
        content = response.content.decode()
        # Year facet links should go to /search/ with type=entry
        self.assertIn("/search/?", content)
        self.assertIn("type=entry", content)

    def test_entries_page_has_feed_icon(self):
        EntryFactory()
        response = self.client.get("/entries/")
        self.assertContains(response, "/atom/entries/")
        self.assertContains(response, "Atom feed")

    def test_blogmarks_page_has_feed_icon(self):
        BlogmarkFactory()
        response = self.client.get("/blogmarks/")
        self.assertContains(response, "/atom/links/")
        self.assertContains(response, "Atom feed")

    def test_quotations_page_has_feed_icon(self):
        QuotationFactory()
        response = self.client.get("/quotations/")
        self.assertContains(response, "/atom/quotations/")
        self.assertContains(response, "Atom feed")

    def test_notes_page_has_feed_icon(self):
        NoteFactory()
        response = self.client.get("/notes/")
        self.assertContains(response, "/atom/notes/")
        self.assertContains(response, "Atom feed")

    def test_beats_page_has_feed_icon(self):
        BeatFactory()
        response = self.client.get("/elsewhere/")
        self.assertContains(response, "/atom/beats/")
        self.assertContains(response, "Atom feed")

    def test_beat_type_listing_page_has_feed_icon(self):
        BeatFactory(title="Tool beat", beat_type="tool")
        response = self.client.get("/elsewhere/tool/")
        self.assertContains(response, "/atom/beats/tool/")
        self.assertContains(response, "Atom feed")

    def test_beat_type_listing_all_types_have_feed_icon(self):
        for beat_type in [
            "release",
            "til",
            "til_update",
            "research",
            "tool",
            "museum",
            "comment",
        ]:
            BeatFactory(beat_type=beat_type)
            response = self.client.get(f"/elsewhere/{beat_type}/")
            self.assertContains(
                response,
                f"/atom/beats/{beat_type}/",
                msg_prefix=f"Missing feed link for {beat_type}",
            )
            self.assertContains(
                response,
                "Atom feed",
                msg_prefix=f"Missing Atom feed icon for {beat_type}",
            )

    def test_atom_beats_by_type_feed(self):
        BeatFactory(title="Tool One", beat_type="tool")
        BeatFactory(title="Release One", beat_type="release")
        response = self.client.get("/atom/beats/tool/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Tool One")
        self.assertNotContains(response, "Release One")

    def test_atom_beats_by_type_feed_invalid_type_404s(self):
        response = self.client.get("/atom/beats/notarealtype/")
        self.assertEqual(response.status_code, 404)


class TagSearchTests(TransactionTestCase):
    def setUp(self):
        self.tag = Tag.objects.create(tag="python")
        for name in ("legacy-python", "legacy-python-2", "historic"):
            PreviousTagName.objects.create(tag=self.tag, previous_name=name)
        Tag.objects.create(tag="ruby")

    def test_public_search_matches_current_and_previous_names(self):
        for query in ("python", "PYTH", "legacy", "ACY-PY", "historic", " legacy "):
            with self.subTest(query=query):
                response = self.client.get("/tags-autocomplete/", {"q": query})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [(tag["id"], tag["tag"]) for tag in response.json()["tags"]],
                    [(self.tag.pk, "python")],
                )
                response = self.client.get("/tools/search-tags/", {"q": query})
                self.assertEqual(response.json(), {"tags": ["python"]})

    def test_public_search_empty_or_unmatched_query(self):
        for path in ("/tags-autocomplete/", "/tools/search-tags/"):
            for query in ("", "  ", "missing"):
                with self.subTest(path=path, query=query):
                    response = self.client.get(path, {"q": query})
                    self.assertEqual(response.json(), {"tags": []})

    def test_public_autocomplete_debug_escapes_query(self):
        for query, escaped_query in (
            (
                "<script>alert(1)</script>",
                "&lt;script&gt;alert(1)&lt;/script&gt;",
            ),
            (
                "</code><svg/onload=alert(1)>",
                "&lt;/code&gt;&lt;svg/onload=alert(1)&gt;",
            ),
        ):
            with self.subTest(query=query):
                response = self.client.get(
                    "/tags-autocomplete/", {"q": query, "debug": "1"}
                )
                self.assertContains(response, escaped_query)
                self.assertNotContains(response, query)
                self.assertContains(response, "<pre>[]</pre>")

    def test_public_autocomplete_debug_escapes_results(self):
        description = '</pre><script>alert(1)</script><p>"Fish & chips"</p>'
        self.tag.description = description
        self.tag.save()

        response = self.client.get("/tags-autocomplete/", {"q": "python", "debug": "1"})
        self.assertContains(
            response, "&lt;/pre&gt;&lt;script&gt;alert(1)&lt;/script&gt;"
        )
        self.assertContains(response, "Fish &amp; chips")
        self.assertContains(response, "SELECT")
        self.assertNotContains(response, "<script>")

        response = self.client.get("/tags-autocomplete/", {"q": "python"})
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.json()["tags"][0]["description"], description)

    def test_public_autocomplete_counts_are_not_multiplied_by_aliases(self):
        for factory in (
            EntryFactory,
            BlogmarkFactory,
            QuotationFactory,
            NoteFactory,
            BeatFactory,
        ):
            factory(is_draft=False).tags.add(self.tag)
            factory(is_draft=True).tags.add(self.tag)

        response = self.client.get("/tags-autocomplete/", {"q": "python"})
        tags = response.json()["tags"]
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0]["count"], 5)
        for content_type in ("entry", "blogmark", "quotation", "note", "beat"):
            self.assertEqual(tags[0]["total_" + content_type], 1)

    def test_exact_previous_name_is_prioritized_before_result_limit(self):
        entry = EntryFactory()
        for i in range(6):
            entry.tags.add(Tag.objects.create(tag=f"legacy-python-extra-{i}"))

        response = self.client.get("/tags-autocomplete/", {"q": "LEGACY-PYTHON"})
        tags = response.json()["tags"]
        self.assertEqual(len(tags), 5)
        self.assertEqual(tags[0]["id"], self.tag.pk)
        self.assertEqual(tags[0]["is_exact_match"], 1)

    def test_tools_search_keeps_length_ordering(self):
        short_tag = Tag.objects.create(tag="py")
        PreviousTagName.objects.create(tag=short_tag, previous_name="legacy-py")
        response = self.client.get("/tools/search-tags/", {"q": "legacy"})
        self.assertEqual(response.json(), {"tags": ["py", "python"]})

    def test_admin_autocomplete_matches_current_and_previous_prefixes(self):
        admin = User.objects.create_superuser("admin", "a@example.com", "password")
        self.client.force_login(admin)
        for app_label, model in (
            ("blog", "entry"),
            ("blog", "blogmark"),
            ("blog", "quotation"),
            ("blog", "note"),
            ("blog", "beat"),
            ("guides", "chapter"),
        ):
            for query in ("py", "python", "LEGACY", "historic", " legacy "):
                with self.subTest(model=model, query=query):
                    response = self.client.get(
                        "/admin/autocomplete/",
                        {
                            "app_label": app_label,
                            "model_name": model,
                            "field_name": "tags",
                            "term": query,
                        },
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        response.json(),
                        {
                            "results": [{"id": str(self.tag.pk), "text": "python"}],
                            "pagination": {"more": False},
                        },
                    )

    def test_admin_search_preserves_queryset_and_prefix_matching(self):
        from blog.admin import TagAdmin
        from django.contrib import admin
        from django.test import RequestFactory

        tag_admin = TagAdmin(Tag, admin.site)
        request = RequestFactory().get("/admin/blog/tag/")
        short_tag = Tag.objects.create(tag="py")
        PreviousTagName.objects.create(tag=short_tag, previous_name="legacy-py")

        results, may_have_duplicates = tag_admin.get_search_results(
            request, Tag.objects.all(), "legacy"
        )
        self.assertEqual(list(results), [short_tag, self.tag])
        self.assertFalse(may_have_duplicates)

        results, _ = tag_admin.get_search_results(
            request, Tag.objects.exclude(pk=self.tag.pk), "historic"
        )
        self.assertFalse(results.exists())

        for query in ("egacy", "missing"):
            results, _ = tag_admin.get_search_results(request, Tag.objects.all(), query)
            self.assertFalse(results.exists())

        results, _ = tag_admin.get_search_results(request, Tag.objects.all(), "  ")
        self.assertEqual(set(results), set(Tag.objects.all()))

    def test_admin_tag_changelist_searches_previous_names(self):
        admin = User.objects.create_superuser("admin", "a@example.com", "password")
        self.client.force_login(admin)
        response = self.client.get("/admin/blog/tag/", {"q": "legacy"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].result_list), [self.tag])

    def test_tag_index_includes_previous_names_for_filtering(self):
        from bs4 import BeautifulSoup

        for _ in range(2):
            EntryFactory().tags.add(self.tag)
        EntryFactory().tags.add(Tag.objects.get(tag="ruby"))

        response = self.client.get("/tags/")
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.content, "html.parser")
        tags = soup.select('#tagcloud a[href="/tags/python/"]')
        self.assertEqual(len(tags), 1)
        self.assertEqual(
            set(tags[0]["data-previous-names"].split()),
            {"legacy-python", "legacy-python-2", "historic"},
        )
        self.assertEqual(tags[0].get_text(), "python 2")


class MergeTagsTests(TransactionTestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staff", password="password", is_staff=True
        )
        self.regular_user = User.objects.create_user(
            username="regular", password="password", is_staff=False
        )

    def test_merge_tags_requires_staff(self):
        """Non-staff users should be redirected to login."""
        response = self.client.get("/admin/merge-tags/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response.url)

        self.client.login(username="regular", password="password")
        response = self.client.get("/admin/merge-tags/")
        self.assertEqual(response.status_code, 302)

    def test_merge_tags_page_loads_for_staff(self):
        """Staff users can access the merge tags page."""
        self.client.login(username="staff", password="password")
        response = self.client.get("/admin/merge-tags/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Merge Tags")

    def test_merge_tags_shows_confirmation(self):
        """Selecting two tags shows a confirmation screen with counts."""
        source_tag = Tag.objects.create(tag="source-tag")
        dest_tag = Tag.objects.create(tag="dest-tag")

        entry = EntryFactory()
        entry.tags.add(source_tag)
        blogmark = BlogmarkFactory()
        blogmark.tags.add(source_tag)

        self.client.login(username="staff", password="password")
        response = self.client.get(
            "/admin/merge-tags/?source=source-tag&destination=dest-tag"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm Tag Merge")
        self.assertContains(response, "source-tag")
        self.assertContains(response, "dest-tag")

    def test_merge_tags_performs_merge(self):
        """Merging tags re-tags content and deletes the source tag."""
        source_tag = Tag.objects.create(tag="old-tag")
        dest_tag = Tag.objects.create(tag="new-tag")

        entry = EntryFactory()
        entry.tags.add(source_tag)
        blogmark = BlogmarkFactory()
        blogmark.tags.add(source_tag)
        quotation = QuotationFactory()
        quotation.tags.add(source_tag)
        note = NoteFactory()
        note.tags.add(source_tag)

        self.client.login(username="staff", password="password")
        response = self.client.post(
            "/admin/merge-tags/",
            {"source": "old-tag", "destination": "new-tag", "confirm": "yes"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Successfully merged")

        # Verify source tag was deleted
        self.assertFalse(Tag.objects.filter(tag="old-tag").exists())

        # Verify content is now tagged with destination tag
        entry.refresh_from_db()
        blogmark.refresh_from_db()
        quotation.refresh_from_db()
        note.refresh_from_db()

        self.assertIn(dest_tag, entry.tags.all())
        self.assertIn(dest_tag, blogmark.tags.all())
        self.assertIn(dest_tag, quotation.tags.all())
        self.assertIn(dest_tag, note.tags.all())

        self.assertNotIn(source_tag, entry.tags.all())

    def test_merge_creates_previous_tag_name(self):
        """Merging tags creates a PreviousTagName for redirects."""
        source_tag = Tag.objects.create(tag="redirect-from")
        dest_tag = Tag.objects.create(tag="redirect-to")

        entry = EntryFactory()
        entry.tags.add(source_tag)

        self.client.login(username="staff", password="password")
        self.client.post(
            "/admin/merge-tags/",
            {"source": "redirect-from", "destination": "redirect-to", "confirm": "yes"},
        )

        # Verify PreviousTagName was created
        previous = PreviousTagName.objects.get(previous_name="redirect-from")
        self.assertEqual(previous.tag.tag, "redirect-to")

        # Verify redirect works (redirects to /tag/ which then redirects to /tags/)
        response = self.client.get("/tags/redirect-from/")
        self.assertEqual(response.status_code, 301)
        self.assertIn("redirect-to", response.url)

    def test_previous_names_survive_repeated_merges(self):
        source = Tag.objects.create(tag="original")
        source.rename_tag("renamed")
        Tag.objects.create(tag="intermediate")
        destination = Tag.objects.create(tag="destination")
        EntryFactory().tags.add(source)

        self.staff_user.is_superuser = True
        self.staff_user.save()
        self.client.force_login(self.staff_user)
        for source_name, destination_name in (
            ("renamed", "intermediate"),
            ("intermediate", "destination"),
        ):
            response = self.client.post(
                "/admin/merge-tags/",
                {
                    "source": source_name,
                    "destination": destination_name,
                    "confirm": "yes",
                },
            )
            self.assertContains(response, "Successfully merged")

        for name in ("original", "renamed", "intermediate"):
            with self.subTest(name=name):
                self.assertEqual(
                    PreviousTagName.objects.get(previous_name=name).tag, destination
                )
                response = self.client.get("/tags-autocomplete/", {"q": name})
                self.assertEqual(
                    [tag["tag"] for tag in response.json()["tags"]], ["destination"]
                )
                response = self.client.get("/tools/search-tags/", {"q": name})
                self.assertEqual(response.json(), {"tags": ["destination"]})
                response = self.client.get(
                    "/admin/autocomplete/",
                    {
                        "app_label": "blog",
                        "model_name": "entry",
                        "field_name": "tags",
                        "term": name,
                    },
                )
                self.assertEqual(
                    response.json()["results"],
                    [{"id": str(destination.pk), "text": "destination"}],
                )
                response = self.client.get(f"/tags/{name}/", follow=True)
                self.assertEqual(response.redirect_chain[-1][0], "/tags/destination/")
                self.assertEqual(response.status_code, 200)

    def test_merge_creates_tag_merge_record(self):
        """Merging tags creates a TagMerge record with details."""
        source_tag = Tag.objects.create(tag="merge-source")
        dest_tag = Tag.objects.create(tag="merge-dest")

        entry = EntryFactory()
        entry.tags.add(source_tag)
        blogmark = BlogmarkFactory()
        blogmark.tags.add(source_tag)

        self.client.login(username="staff", password="password")
        self.client.post(
            "/admin/merge-tags/",
            {"source": "merge-source", "destination": "merge-dest", "confirm": "yes"},
        )

        # Verify TagMerge record was created
        merge_record = TagMerge.objects.get(source_tag_name="merge-source")
        self.assertEqual(merge_record.destination_tag_name, "merge-dest")
        self.assertEqual(merge_record.destination_tag, dest_tag)
        self.assertIn(entry.pk, merge_record.details["entries"]["added"])
        self.assertIn(blogmark.pk, merge_record.details["blogmarks"]["added"])

    def test_merge_handles_items_already_tagged(self):
        """Items that already have the destination tag are tracked separately."""
        source_tag = Tag.objects.create(tag="old-tag")
        dest_tag = Tag.objects.create(tag="new-tag")

        # Entry has only source tag - will get destination added
        entry_needs_tag = EntryFactory()
        entry_needs_tag.tags.add(source_tag)

        # Blogmark has both tags - destination won't be added
        blogmark_has_both = BlogmarkFactory()
        blogmark_has_both.tags.add(source_tag)
        blogmark_has_both.tags.add(dest_tag)

        self.client.login(username="staff", password="password")
        response = self.client.post(
            "/admin/merge-tags/",
            {"source": "old-tag", "destination": "new-tag", "confirm": "yes"},
        )
        self.assertEqual(response.status_code, 200)

        # Verify the success message differentiates
        self.assertContains(response, "Added &#x27;new-tag&#x27; tag to 1 item(s)")
        self.assertContains(
            response, "Removed &#x27;old-tag&#x27; from 1 item(s) that already had"
        )

        # Verify TagMerge record has correct structure
        merge_record = TagMerge.objects.get(source_tag_name="old-tag")
        self.assertIn(entry_needs_tag.pk, merge_record.details["entries"]["added"])
        self.assertIn(
            blogmark_has_both.pk, merge_record.details["blogmarks"]["already_tagged"]
        )

        # Verify both items now have only dest_tag
        entry_needs_tag.refresh_from_db()
        blogmark_has_both.refresh_from_db()
        self.assertIn(dest_tag, entry_needs_tag.tags.all())
        self.assertIn(dest_tag, blogmark_has_both.tags.all())
        self.assertFalse(Tag.objects.filter(tag="old-tag").exists())

    def test_merge_same_tag_error(self):
        """Merging a tag into itself should show an error."""
        tag = Tag.objects.create(tag="same-tag")

        self.client.login(username="staff", password="password")
        response = self.client.get(
            "/admin/merge-tags/?source=same-tag&destination=same-tag"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Source and destination tags must be different")

    def test_merge_nonexistent_tag_error(self):
        """Merging with a nonexistent tag should show an error."""
        Tag.objects.create(tag="existing-tag")

        self.client.login(username="staff", password="password")
        response = self.client.get(
            "/admin/merge-tags/?source=nonexistent&destination=existing-tag"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Source tag &#x27;nonexistent&#x27; not found")

    def test_tag_merge_admin_change_page(self):
        """The TagMerge admin change page should load without errors."""
        # Create a superuser for admin access
        superuser = User.objects.create_superuser(
            username="admin", password="adminpass", email="admin@example.com"
        )

        # Create a TagMerge record directly
        dest_tag = Tag.objects.create(tag="dest-tag")
        merge_record = TagMerge.objects.create(
            source_tag_name="source-tag",
            destination_tag=dest_tag,
            destination_tag_name="dest-tag",
            details={
                "entries": {"added": [1, 2], "already_tagged": []},
                "blogmarks": {"added": [], "already_tagged": [3]},
            },
        )

        self.client.login(username="admin", password="adminpass")
        response = self.client.get(f"/admin/blog/tagmerge/{merge_record.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "source-tag")
        self.assertContains(response, "dest-tag")


class AdminAutosaveTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@b.com", "password")
        self.client.force_login(self.admin)

    def make_quotation(self):
        return QuotationFactory(
            created=datetime.datetime(2026, 5, 29, 14, 0, tzinfo=datetime.timezone.utc),
            is_draft=True,
            quotation="Original quote",
            source="Original source",
            slug="original-quote",
            metadata={},
        )

    def post_quotation_change(self, quotation, quotation_text, autosave=False):
        data = {
            "created_0": "2026-05-29",
            "created_1": "14:00:00",
            "slug": "original-quote",
            "metadata": "{}",
            "card_image": "",
            "series": "",
            "is_draft": "on",
            "quotation": quotation_text,
            "source": "Original source",
            "source_url": "",
            "context": "",
            "_continue": "1",
        }
        if autosave:
            data["_autosave"] = "1"
        return self.client.post(f"/admin/blog/quotation/{quotation.pk}/change/", data)

    def log_entries_for(self, obj):
        return LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(obj), object_id=str(obj.pk)
        )

    def test_autosave_change_does_not_create_admin_log_entry(self):
        quotation = self.make_quotation()
        log_entries = self.log_entries_for(quotation)
        self.assertEqual(log_entries.count(), 0)

        response = self.post_quotation_change(
            quotation, "Autosaved quote", autosave=True
        )

        self.assertEqual(response.status_code, 204)
        quotation.refresh_from_db()
        self.assertEqual(quotation.quotation, "Autosaved quote")
        self.assertEqual(log_entries.count(), 0)

    def test_normal_change_still_creates_admin_log_entry(self):
        quotation = self.make_quotation()
        log_entries = self.log_entries_for(quotation)
        self.assertEqual(log_entries.count(), 0)

        response = self.post_quotation_change(quotation, "Saved quote")

        self.assertEqual(response.status_code, 302)
        quotation.refresh_from_db()
        self.assertEqual(quotation.quotation, "Saved quote")
        self.assertEqual(log_entries.count(), 1)

    def test_preview_enabled_admin_uses_relative_view_on_site_url(self):
        for obj in (self.make_quotation(), self.make_beat()):
            with self.subTest(model=obj._meta.model_name):
                response = self.client.get(
                    f"/admin/blog/{obj._meta.model_name}/{obj.pk}/change/"
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    f'href="{obj.get_absolute_url()}" class="viewsitelink"',
                )
                self.assertNotContains(
                    response,
                    f"/admin/r/{ContentType.objects.get_for_model(obj).pk}/{obj.pk}/",
                )

    def make_beat(self):
        return BeatFactory(
            created=datetime.datetime(2026, 5, 29, 14, 0, tzinfo=datetime.timezone.utc),
            is_draft=True,
            slug="original-beat",
            metadata={},
            beat_type="release",
            title="Original beat",
            url="https://example.com/",
        )

    def post_beat_change(self, beat, title, autosave=False):
        data = {
            "created_0": "2026-05-29",
            "created_1": "14:00:00",
            "slug": "original-beat",
            "metadata": "{}",
            "card_image": "",
            "series": "",
            "is_draft": "on",
            "beat_type": "release",
            "title": title,
            "url": "https://example.com/",
            "commentary": "",
            "image_url": "",
            "image_alt": "",
            "note": "",
            "_continue": "1",
        }
        if autosave:
            data["_autosave"] = "1"
        return self.client.post(f"/admin/blog/beat/{beat.pk}/change/", data)

    def test_beat_autosave_change_does_not_create_admin_log_entry(self):
        beat = self.make_beat()
        log_entries = self.log_entries_for(beat)
        self.assertEqual(log_entries.count(), 0)

        response = self.post_beat_change(beat, "Autosaved beat", autosave=True)

        self.assertEqual(response.status_code, 204)
        beat.refresh_from_db()
        self.assertEqual(beat.title, "Autosaved beat")
        self.assertEqual(log_entries.count(), 0)

    def test_make_live_action_publishes_selected_drafts(self):
        beat = self.make_beat()
        other = BeatFactory(is_draft=True)
        already_live = BeatFactory(is_draft=False)

        response = self.client.post(
            "/admin/blog/beat/",
            {"action": "make_live", "_selected_action": [beat.pk, already_live.pk]},
            follow=True,
        )

        self.assertContains(response, "Made 1 draft beat live.")
        beat.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(beat.is_draft)
        self.assertTrue(other.is_draft)
        self.assertEqual(self.log_entries_for(beat).count(), 1)
        self.assertEqual(self.log_entries_for(already_live).count(), 0)

    def test_make_live_action_skips_replacement_entries(self):
        note = NoteFactory()
        replacement = EntryFactory(is_draft=True, replacement_note=note)
        plain = EntryFactory(is_draft=True)

        response = self.client.post(
            "/admin/blog/entry/",
            {"action": "make_live", "_selected_action": [replacement.pk, plain.pk]},
            follow=True,
        )

        self.assertContains(response, "Skipped 1 replacement draft(s)")
        replacement.refresh_from_db()
        plain.refresh_from_db()
        self.assertTrue(replacement.is_draft)
        self.assertFalse(plain.is_draft)

    def test_beat_normal_change_still_creates_admin_log_entry(self):
        beat = self.make_beat()
        log_entries = self.log_entries_for(beat)
        self.assertEqual(log_entries.count(), 0)

        response = self.post_beat_change(beat, "Saved beat")

        self.assertEqual(response.status_code, 302)
        beat.refresh_from_db()
        self.assertEqual(beat.title, "Saved beat")
        self.assertEqual(log_entries.count(), 1)


class TagThroughModelStrTests(TransactionTestCase):
    """Tests for the monkey-patched __str__ methods on tag through models."""

    def test_entry_tag_through_str(self):
        """Entry tag through model __str__ includes title and admin link."""
        from blog.models import Entry

        tag = Tag.objects.create(tag="test-tag")
        entry = EntryFactory(title="My Test Entry Title")
        entry.tags.add(tag)

        through_obj = Entry.tags.through.objects.get(entry=entry, tag=tag)
        str_repr = str(through_obj)

        self.assertIn("Entry:", str_repr)
        self.assertIn("My Test Entry Title", str_repr)
        self.assertIn(f"/admin/blog/entry/{entry.pk}/change/", str_repr)
        self.assertIn("<a href=", str_repr)

    def test_blogmark_tag_through_str(self):
        """Blogmark tag through model __str__ includes link_title and admin link."""
        from blog.models import Blogmark

        tag = Tag.objects.create(tag="test-tag")
        blogmark = BlogmarkFactory(link_title="Interesting Article")
        blogmark.tags.add(tag)

        through_obj = Blogmark.tags.through.objects.get(blogmark=blogmark, tag=tag)
        str_repr = str(through_obj)

        self.assertIn("Blogmark:", str_repr)
        self.assertIn("Interesting Article", str_repr)
        self.assertIn(f"/admin/blog/blogmark/{blogmark.pk}/change/", str_repr)

    def test_quotation_tag_through_str(self):
        """Quotation tag through model __str__ includes source and admin link."""
        from blog.models import Quotation

        tag = Tag.objects.create(tag="test-tag")
        quotation = QuotationFactory(source="Famous Person")
        quotation.tags.add(tag)

        through_obj = Quotation.tags.through.objects.get(quotation=quotation, tag=tag)
        str_repr = str(through_obj)

        self.assertIn("Quotation:", str_repr)
        self.assertIn("Famous Person", str_repr)
        self.assertIn(f"/admin/blog/quotation/{quotation.pk}/change/", str_repr)

    def test_note_tag_through_str(self):
        """Note tag through model __str__ includes truncated body and admin link."""
        from blog.models import Note

        tag = Tag.objects.create(tag="test-tag")
        note = NoteFactory(body="This is a short note")
        note.tags.add(tag)

        through_obj = Note.tags.through.objects.get(note=note, tag=tag)
        str_repr = str(through_obj)

        self.assertIn("Note:", str_repr)
        self.assertIn("This is a short note", str_repr)
        self.assertIn(f"/admin/blog/note/{note.pk}/change/", str_repr)

    def test_note_tag_through_str_truncates_long_body(self):
        """Note tag through model __str__ truncates long body to 50 chars."""
        from blog.models import Note

        tag = Tag.objects.create(tag="test-tag")
        long_body = "A" * 100  # 100 character body
        note = NoteFactory(body=long_body)
        note.tags.add(tag)

        through_obj = Note.tags.through.objects.get(note=note, tag=tag)
        str_repr = str(through_obj)

        # Should have first 50 chars + "..."
        self.assertIn("A" * 50 + "...", str_repr)
        # Should not have the full 100 chars
        self.assertNotIn("A" * 100, str_repr)


class TagAdminDeleteTests(TransactionTestCase):
    """Tests for the tag admin delete confirmation page."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", password="adminpass", email="admin@example.com"
        )
        self.client.login(username="admin", password="adminpass")

    def test_tag_delete_confirmation_shows_entry_titles(self):
        """Tag delete confirmation page shows entry titles with admin links."""
        tag = Tag.objects.create(tag="delete-me")
        entry = EntryFactory(title="Entry To Be Affected")
        entry.tags.add(tag)

        response = self.client.get(f"/admin/blog/tag/{tag.pk}/delete/")
        self.assertEqual(response.status_code, 200)

        # Should show the entry title, not just "Entry_tags object (123)"
        self.assertContains(response, "Entry To Be Affected")
        self.assertContains(response, f"/admin/blog/entry/{entry.pk}/change/")

    def test_tag_delete_confirmation_shows_blogmark_titles(self):
        """Tag delete confirmation page shows blogmark titles with admin links."""
        tag = Tag.objects.create(tag="delete-me")
        blogmark = BlogmarkFactory(link_title="Blogmark Link Title")
        blogmark.tags.add(tag)

        response = self.client.get(f"/admin/blog/tag/{tag.pk}/delete/")
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Blogmark Link Title")
        self.assertContains(response, f"/admin/blog/blogmark/{blogmark.pk}/change/")

    def test_tag_delete_confirmation_shows_quotation_sources(self):
        """Tag delete confirmation page shows quotation sources with admin links."""
        tag = Tag.objects.create(tag="delete-me")
        quotation = QuotationFactory(source="Quotation Source Name")
        quotation.tags.add(tag)

        response = self.client.get(f"/admin/blog/tag/{tag.pk}/delete/")
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Quotation Source Name")
        self.assertContains(response, f"/admin/blog/quotation/{quotation.pk}/change/")

    def test_tag_delete_confirmation_shows_note_body(self):
        """Tag delete confirmation page shows note body with admin links."""
        tag = Tag.objects.create(tag="delete-me")
        note = NoteFactory(body="Note body content here")
        note.tags.add(tag)

        response = self.client.get(f"/admin/blog/tag/{tag.pk}/delete/")
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Note body content here")
        self.assertContains(response, f"/admin/blog/note/{note.pk}/change/")

    def test_tag_delete_confirmation_shows_multiple_content_types(self):
        """Tag delete confirmation shows all content types with proper titles."""
        tag = Tag.objects.create(tag="multi-content-tag")

        entry = EntryFactory(title="Test Entry")
        blogmark = BlogmarkFactory(link_title="Test Blogmark")
        quotation = QuotationFactory(source="Test Quotation")
        note = NoteFactory(body="Test Note")

        entry.tags.add(tag)
        blogmark.tags.add(tag)
        quotation.tags.add(tag)
        note.tags.add(tag)

        response = self.client.get(f"/admin/blog/tag/{tag.pk}/delete/")
        self.assertEqual(response.status_code, 200)

        # All content should be shown with meaningful titles
        self.assertContains(response, "Test Entry")
        self.assertContains(response, "Test Blogmark")
        self.assertContains(response, "Test Quotation")
        self.assertContains(response, "Test Note")

        # All admin links should be present
        self.assertContains(response, f"/admin/blog/entry/{entry.pk}/change/")
        self.assertContains(response, f"/admin/blog/blogmark/{blogmark.pk}/change/")
        self.assertContains(response, f"/admin/blog/quotation/{quotation.pk}/change/")
        self.assertContains(response, f"/admin/blog/note/{note.pk}/change/")


class RandomTagRedirectTests(TransactionTestCase):
    """Tests for the /random/TAG/ endpoint."""

    def test_random_tag_redirect_returns_all_types(self):
        """
        Test that /random/TAG/ can return all four content types.
        Creates one of each type with the same tag and loops until
        all four types have been returned, or fails after 1000 tries.
        """
        tag = Tag.objects.create(tag="random-test-tag")

        entry = EntryFactory(title="Random Test Entry")
        entry.tags.add(tag)

        blogmark = BlogmarkFactory(link_title="Random Test Blogmark")
        blogmark.tags.add(tag)

        quotation = QuotationFactory(source="Random Test Quotation")
        quotation.tags.add(tag)

        note = NoteFactory(body="Random Test Note")
        note.tags.add(tag)

        # Track which content types we've seen
        seen_types = set()
        expected_urls = {
            entry.get_absolute_url(): "entry",
            blogmark.get_absolute_url(): "blogmark",
            quotation.get_absolute_url(): "quotation",
            note.get_absolute_url(): "note",
        }

        max_iterations = 1000
        for i in range(max_iterations):
            response = self.client.get("/random/random-test-tag/")
            self.assertEqual(response.status_code, 302)

            # Get the redirect URL
            redirect_url = response.url

            # Figure out which type this is
            if redirect_url in expected_urls:
                seen_types.add(expected_urls[redirect_url])

            # Check if we've seen all types
            if len(seen_types) == 4:
                break
        else:
            self.fail(
                f"Did not see all 4 content types after {max_iterations} iterations. "
                f"Only saw: {seen_types}"
            )

    def test_random_tag_redirect_has_no_cache_headers(self):
        """Test that /random/TAG/ returns no-cache headers."""
        tag = Tag.objects.create(tag="cache-test-tag")
        entry = EntryFactory()
        entry.tags.add(tag)

        response = self.client.get("/random/cache-test-tag/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Cache-Control"],
            "private, no-cache, no-store, must-revalidate",
        )
        self.assertEqual(response.headers["Pragma"], "no-cache")
        self.assertEqual(response.headers["Expires"], "0")

    def test_random_tag_redirect_404_for_nonexistent_tag(self):
        """Test that /random/TAG/ returns 404 for nonexistent tag."""
        response = self.client.get("/random/nonexistent-tag/")
        self.assertEqual(response.status_code, 404)

    def test_random_tag_redirect_404_for_empty_tag(self):
        """Test that /random/TAG/ returns 404 for tag with no items."""
        tag = Tag.objects.create(tag="empty-tag")
        response = self.client.get("/random/empty-tag/")
        self.assertEqual(response.status_code, 404)

    def test_random_tag_redirect_excludes_drafts(self):
        """Test that /random/TAG/ excludes draft items."""
        tag = Tag.objects.create(tag="draft-test-tag")

        # Create draft items only
        draft_entry = EntryFactory(is_draft=True)
        draft_entry.tags.add(tag)

        # Should get 404 since only draft items exist
        response = self.client.get("/random/draft-test-tag/")
        self.assertEqual(response.status_code, 404)

        # Now add a published item
        published_entry = EntryFactory(is_draft=False)
        published_entry.tags.add(tag)

        # Should redirect to the published item
        response = self.client.get("/random/draft-test-tag/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, published_entry.get_absolute_url())


class BulkTagIdFilterTests(TransactionTestCase):
    """Tests for filtering search/bulk-tag results by specific IDs."""

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staff", password="password", is_staff=True
        )
        self.client.login(username="staff", password="password")

        # Create test data
        self.entry1 = EntryFactory(title="Entry One")
        self.entry2 = EntryFactory(title="Entry Two")
        self.entry3 = EntryFactory(title="Entry Three")

        self.note1 = NoteFactory(body="Note One")
        self.note2 = NoteFactory(body="Note Two")

        self.quotation1 = QuotationFactory(source="Quotation One")
        self.quotation2 = QuotationFactory(source="Quotation Two")

        self.blogmark1 = BlogmarkFactory(link_title="Blogmark One")
        self.blogmark2 = BlogmarkFactory(link_title="Blogmark Two")

    def test_filter_entries_by_id(self):
        """Filtering by entries= should only show those entries."""
        ids = f"{self.entry1.pk},{self.entry3.pk}"
        response = self.client.get(f"/admin/bulk-tag/?entries={ids}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 2)
        result_types = {r["type"] for r in response.context["results"]}
        self.assertEqual(result_types, {"entry"})
        result_pks = {r["obj"].pk for r in response.context["results"]}
        self.assertIn(self.entry1.pk, result_pks)
        self.assertIn(self.entry3.pk, result_pks)
        self.assertNotIn(self.entry2.pk, result_pks)

    def test_filter_notes_by_id(self):
        """Filtering by notes= should only show those notes."""
        ids = f"{self.note1.pk}"
        response = self.client.get(f"/admin/bulk-tag/?notes={ids}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 1)
        result_pks = {r["obj"].pk for r in response.context["results"]}
        self.assertIn(self.note1.pk, result_pks)
        self.assertNotIn(self.note2.pk, result_pks)

    def test_filter_multiple_types_by_id(self):
        """Filtering by entries= and notes= should show both types."""
        response = self.client.get(
            f"/admin/bulk-tag/?entries={self.entry1.pk}&notes={self.note2.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 2)
        result_types = {r["type"] for r in response.context["results"]}
        self.assertEqual(result_types, {"entry", "note"})

    def test_filter_all_four_types_by_id(self):
        """Filtering by all four type params should show all specified items."""
        response = self.client.get(
            f"/admin/bulk-tag/?entries={self.entry1.pk}"
            f"&notes={self.note1.pk}"
            f"&quotations={self.quotation1.pk}"
            f"&blogmarks={self.blogmark1.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 4)
        result_types = {r["type"] for r in response.context["results"]}
        self.assertEqual(result_types, {"entry", "note", "quotation", "blogmark"})

    def test_id_filter_combined_with_search_query(self):
        """ID filters combined with q= should search within filtered items."""
        entry_a = EntryFactory(title="Unique findable alpha term")
        entry_b = EntryFactory(title="Something else entirely")
        response = self.client.get(
            f"/admin/bulk-tag/?entries={entry_a.pk},{entry_b.pk}&q=alpha"
        )
        self.assertEqual(response.status_code, 200)
        # Only entry_a should match because q=alpha filters within the ID set
        self.assertEqual(response.context["total"], 1)
        self.assertEqual(response.context["results"][0]["obj"].pk, entry_a.pk)

    def test_id_filter_shows_filter_message(self):
        """When filtering by IDs, a message should appear indicating active filters."""
        response = self.client.get(
            f"/admin/bulk-tag/?entries={self.entry1.pk}&notes={self.note1.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Filtered to specific entries, notes")

    def test_id_filter_message_shows_only_active_types(self):
        """Filter message should only list the types being filtered."""
        response = self.client.get(f"/admin/bulk-tag/?entries={self.entry1.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Filtered to specific entries")
        self.assertNotContains(response, "notes")
        self.assertNotContains(response, "quotations")
        self.assertNotContains(response, "blogmarks")

    def test_id_filter_message_has_clear_link(self):
        """Filter message should include a way to clear the filter."""
        response = self.client.get(f"/admin/bulk-tag/?entries={self.entry1.pk}")
        self.assertEqual(response.status_code, 200)
        # Should contain × (cross icon) to clear filters
        self.assertContains(response, "&#x00D7;")

    def test_id_filter_works_on_search_page(self):
        """ID filtering should also work on /search/."""
        response = self.client.get(
            f"/search/?entries={self.entry1.pk},{self.entry2.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 2)
        result_pks = {r["obj"].pk for r in response.context["results"]}
        self.assertIn(self.entry1.pk, result_pks)
        self.assertIn(self.entry2.pk, result_pks)
        self.assertNotIn(self.entry3.pk, result_pks)

    def test_id_filter_excludes_unspecified_types(self):
        """When ID filters are active, types not mentioned should be excluded."""
        response = self.client.get(f"/admin/bulk-tag/?entries={self.entry1.pk}")
        self.assertEqual(response.status_code, 200)
        # Should only have entry results, no notes/blogmarks/quotations
        result_types = {r["type"] for r in response.context["results"]}
        self.assertEqual(result_types, {"entry"})

    def test_id_filter_invalid_ids_ignored(self):
        """Invalid (non-numeric) IDs should be ignored."""
        response = self.client.get(
            f"/admin/bulk-tag/?entries={self.entry1.pk},abc,999999"
        )
        self.assertEqual(response.status_code, 200)
        # Only the valid existing entry should be found
        self.assertEqual(response.context["total"], 1)

    def test_id_filter_preserves_hidden_fields_in_form(self):
        """ID filter params should be preserved as hidden form fields."""
        response = self.client.get(
            f"/admin/bulk-tag/?entries={self.entry1.pk},{self.entry2.pk}&notes={self.note1.pk}"
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            f'name="entries" value="{self.entry1.pk},{self.entry2.pk}"', content
        )
        self.assertIn(f'name="notes" value="{self.note1.pk}"', content)

    def test_filter_chapters_by_id(self):
        """Filtering by chapters= should only show those chapters."""
        guide = GuideFactory()
        chapter1 = ChapterFactory(guide=guide, title="Chapter One")
        chapter2 = ChapterFactory(guide=guide, title="Chapter Two")
        ids = f"{chapter1.pk}"
        response = self.client.get(f"/admin/bulk-tag/?chapters={ids}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 1)
        result_types = {r["type"] for r in response.context["results"]}
        self.assertEqual(result_types, {"chapter"})
        result_pks = {r["obj"].pk for r in response.context["results"]}
        self.assertIn(chapter1.pk, result_pks)
        self.assertNotIn(chapter2.pk, result_pks)


class BulkTagChapterApiTests(TransactionTestCase):
    """Tests for the api_add_tag endpoint with chapters."""

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staff", password="password", is_staff=True
        )
        self.client.login(username="staff", password="password")

    def test_api_add_tag_to_chapter(self):
        """The api/add-tag/ endpoint should support tagging chapters."""
        guide = GuideFactory()
        chapter = ChapterFactory(guide=guide, title="Test Chapter")
        response = self.client.post(
            "/api/add-tag/",
            {"content_type": "chapter", "object_id": chapter.pk, "tag": "testtag"},
        )
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data["success"])
        self.assertEqual(data["tag"], "testtag")
        # Verify the tag was actually added
        chapter.refresh_from_db()
        self.assertEqual(list(chapter.tags.values_list("tag", flat=True)), ["testtag"])

    def test_api_add_tag_to_chapter_creates_new_tag(self):
        """Tagging a chapter with a new tag should create that tag."""
        guide = GuideFactory()
        chapter = ChapterFactory(guide=guide)
        self.assertFalse(Tag.objects.filter(tag="brandnewtag").exists())
        response = self.client.post(
            "/api/add-tag/",
            {"content_type": "chapter", "object_id": chapter.pk, "tag": "brandnewtag"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Tag.objects.filter(tag="brandnewtag").exists())


class BeatTests(TransactionTestCase):
    def test_beat_on_homepage(self):
        """Beat should appear on the homepage in the mixed timeline."""
        beat = BeatFactory(title="llm-anthropic 0.24", beat_type="release")
        response = self.client.get("/")
        self.assertContains(response, "llm-anthropic 0.24")

    def test_beat_on_homepage_with_beat_label(self):
        """Beat should render with the correct beat-label CSS class."""
        beat = BeatFactory(title="Test Release Beat", beat_type="release")
        response = self.client.get("/")
        self.assertContains(response, 'class="beat-label release"')
        self.assertContains(response, "Release")

    def test_beat_detail_label_links_to_beat_type_listing(self):
        """Beat detail labels should link to their beat type listing page."""
        beat = BeatFactory(title="Test Release Beat", beat_type="release")
        response = self.client.get(beat.get_absolute_url())
        self.assertContains(
            response,
            '<a class="beat-label release" href="/elsewhere/release/">Release</a>',
            html=True,
        )

    def test_beat_til_update_label(self):
        """TIL update beat should render with compound badge."""
        beat = BeatFactory(
            title="Using the LLM Python API",
            beat_type="til_update",
            commentary="Added async streaming",
        )
        response = self.client.get("/")
        self.assertContains(response, 'class="beat-label til-update"')
        self.assertContains(response, "til-update-suffix")
        self.assertContains(response, "Added async streaming")

    def test_beat_commentary_optional(self):
        """Beat without commentary should not render beat-commit span."""
        beat = BeatFactory(title="Test Release", beat_type="release", commentary="")
        response = self.client.get("/")
        self.assertContains(response, "Test Release")
        self.assertNotContains(response, "beat-commit")

    def test_beat_commentary_shown(self):
        """Beat with commentary should render beat-commit span."""
        beat = BeatFactory(
            title="Some TIL",
            beat_type="til_update",
            commentary="Updated section on async",
        )
        response = self.client.get("/")
        self.assertContains(response, "beat-commit")
        self.assertContains(response, "Updated section on async")

    def test_beat_on_archive_month(self):
        """Beat should appear on month archive pages."""
        EntryFactory(
            created=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        )
        beat = BeatFactory(
            title="Archive Beat",
            beat_type="tool",
            created=datetime.datetime(2025, 7, 15, tzinfo=datetime.timezone.utc),
        )
        response = self.client.get("/2025/Jul/")
        self.assertContains(response, "Archive Beat")

    def test_beat_on_archive_day(self):
        """Beat should appear on day archive pages."""
        EntryFactory(
            created=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        )
        beat = BeatFactory(
            title="Day Beat",
            beat_type="research",
            created=datetime.datetime(2025, 7, 15, tzinfo=datetime.timezone.utc),
        )
        response = self.client.get("/2025/Jul/15/")
        self.assertContains(response, "Day Beat")

    def test_beat_on_tag_page(self):
        """Beat should appear on tag pages."""
        tag = Tag.objects.create(tag="cloudflare")
        beat = BeatFactory(title="Tagged Beat", beat_type="til")
        beat.tags.add(tag)
        response = self.client.get("/tags/cloudflare/")
        self.assertContains(response, "Tagged Beat")

    def test_beat_in_search(self):
        """Beat should appear in search results."""
        beat = BeatFactory(title="Searchable Beat Title", beat_type="release")
        response = self.client.get("/search/?type=beat")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Searchable Beat Title")

    def test_beat_detail_page(self):
        """Beat should have its own detail page at the standard URL pattern."""
        EntryFactory()  # Needed for calendar widget
        beat = BeatFactory(title="Detail Beat", beat_type="release")
        response = self.client.get(beat.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Detail Beat")
        self.assertContains(response, "Monthly briefing")
        self.assertContains(response, "Recent articles")
        self.assertContains(response, "This is a <strong>beat</strong>")

    def test_sighting_detail_page_uses_large_gallery_images(self):
        """Sighting detail pages use larger inline photos while preserving the
        captioned gallery lightbox links."""
        EntryFactory()  # Needed for calendar widget
        beat = BeatFactory(
            beat_type="sighting",
            title="Brown Pelican",
            url="https://www.inaturalist.org/observations/9687475",
            commentary="Brown Pelican",
            metadata={
                "started_at": "2026-05-25T09:15:00-07:00",
                "ended_at": "2026-05-25T09:15:00-07:00",
                "observations": [
                    {
                        "uri": "https://www.inaturalist.org/observations/9687475",
                        "common_name": "Brown Pelican",
                        "scientific_name": "Pelecanus occidentalis",
                        "photos": [
                            {
                                "small_url": "https://static.inaturalist.org/photos/1/small.jpg",
                                "large_url": "https://static.inaturalist.org/photos/1/large.jpg",
                                "width": 2048,
                                "height": 1365,
                            },
                            {
                                "small_url": "https://static.inaturalist.org/photos/2/small.jpg",
                                "large_url": "https://static.inaturalist.org/photos/2/large.jpg",
                            },
                        ],
                    }
                ],
            },
        )

        response = self.client.get(beat.get_absolute_url())

        self.assertContains(
            response, 'class="smallhead entry-wide sighting-detail-page"'
        )
        self.assertContains(
            response,
            '<captioned-image-gallery class="sighting-detail-gallery" max-row-items="2">',
        )
        self.assertContains(
            response,
            'href="https://static.inaturalist.org/photos/1/original.jpg"><img src="https://static.inaturalist.org/photos/1/large.jpg"',
        )
        self.assertNotContains(
            response, 'src="https://static.inaturalist.org/photos/1/small.jpg"'
        )
        self.assertNotContains(response, "Monthly briefing")
        self.assertNotContains(response, "Recent articles")
        self.assertNotContains(response, "This is a <strong>beat</strong>")

    def test_sighting_beat_note_on_homepage(self):
        """Sighting beat note should be rendered on the homepage timeline."""
        beat = BeatFactory(
            title="Sighting Note Beat",
            beat_type="sighting",
            commentary="Mallard",
            note="A unique sighting note for the homepage test.",
            metadata={
                "started_at": "2025-07-15T09:15:00-07:00",
                "ended_at": "2025-07-15T09:15:00-07:00",
                "observations": [],
            },
        )
        response = self.client.get("/")
        self.assertContains(response, "A unique sighting note for the homepage test.")
        self.assertContains(response, 'class="beat-note blogmark-body"')

    def test_beat_draft_not_on_homepage(self):
        """Draft beats should not appear on the homepage."""
        beat = BeatFactory(title="draftbeat", beat_type="release", is_draft=True)
        response = self.client.get("/")
        self.assertNotContains(response, "draftbeat")

    def test_beat_draft_detail_page_has_warning(self):
        """Draft beats should show a draft warning on their detail page."""
        EntryFactory()  # Needed for calendar widget
        beat = BeatFactory(
            title="Draft Beat Detail", beat_type="release", is_draft=True
        )
        response = self.client.get(beat.get_absolute_url())
        self.assertContains(response, "This is a draft post")

    def test_beat_excluded_from_everything_feed(self):
        """Beat should not appear in the everything Atom feed."""
        beat = BeatFactory(title="Feed Beat Title", beat_type="release")
        response = self.client.get("/atom/everything/")
        self.assertNotContains(response, "Feed Beat Title")

    def test_beat_redirect_by_id(self):
        """Beat should have a /beat/{id} redirect URL."""
        beat = BeatFactory(title="Redirect Beat", beat_type="release")
        response = self.client.get(f"/beat/{beat.pk}")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.url, beat.get_absolute_url())

    def test_beats_listing_page(self):
        """Beats should have an /elsewhere/ listing page."""
        beat = BeatFactory(title="Listed Beat", beat_type="release")
        response = self.client.get("/elsewhere/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Listed Beat")

    def test_beat_css_loaded(self):
        """Beat CSS classes should be in the stylesheet."""
        beat = BeatFactory(title="CSS Beat", beat_type="release")
        response = self.client.get("/")
        self.assertContains(response, "beat-label")

    def test_beat_all_types_render(self):
        """All beat types should render with their correct label."""
        for beat_type, display in [
            ("release", "Release"),
            ("til", "TIL"),
            ("research", "Research"),
            ("tool", "Tool"),
        ]:
            beat = BeatFactory(title=f"Type {beat_type}", beat_type=beat_type)
        response = self.client.get("/")
        self.assertContains(response, 'class="beat-label release"')
        self.assertContains(response, 'class="beat-label til"')
        self.assertContains(response, 'class="beat-label research"')
        self.assertContains(response, 'class="beat-label tool"')

    def test_beat_in_archive_month_type_counts(self):
        """Beat should appear in archive month type counts."""
        EntryFactory(
            created=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        )
        created = datetime.datetime(2025, 7, 1, tzinfo=datetime.timezone.utc)
        BeatFactory(created=created, beat_type="release")
        EntryFactory(created=created)
        response = self.client.get("/2025/Jul/")
        self.assertContains(response, "beat")


class BeatTypeFacetTests(TransactionTestCase):
    """Tests for surfacing beat types (release, til, etc.) directly in the Type facet."""

    def test_type_counts_include_beat_subtypes(self):
        """Type facet should include beat:release, beat:til etc. instead of just 'beat'."""
        EntryFactory(title="An entry")
        BeatFactory(title="Release beat", beat_type="release")
        BeatFactory(title="TIL beat", beat_type="til")
        BeatFactory(title="Another release", beat_type="release")
        response = self.client.get("/search/?q=")
        type_counts = response.context["type_counts"]
        type_names = [t["type"] for t in type_counts]
        # Should have beat:release and beat:til, not plain "beat"
        self.assertIn("beat:release", type_names)
        self.assertIn("beat:til", type_names)
        self.assertNotIn("beat", type_names)

    def test_type_counts_beat_subtype_counts_correct(self):
        """Each beat subtype should have the correct count."""
        BeatFactory(title="Release 1", beat_type="release")
        BeatFactory(title="Release 2", beat_type="release")
        BeatFactory(title="TIL 1", beat_type="til")
        response = self.client.get("/search/?q=")
        type_counts = response.context["type_counts"]
        counts_by_type = {t["type"]: t["n"] for t in type_counts}
        self.assertEqual(counts_by_type["beat:release"], 2)
        self.assertEqual(counts_by_type["beat:til"], 1)

    def test_filter_by_beat_subtype(self):
        """?type=beat:release should show only release beats."""
        BeatFactory(title="Release beat", beat_type="release")
        BeatFactory(title="TIL beat", beat_type="til")
        EntryFactory(title="An entry")
        response = self.client.get("/search/?type=beat:release")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Release beat")
        self.assertNotContains(response, "TIL beat")
        self.assertNotContains(response, "An entry")

    def test_filter_by_beat_subtype_til(self):
        """?type=beat:til should show only TIL beats."""
        BeatFactory(title="Release beat", beat_type="release")
        BeatFactory(title="TIL beat", beat_type="til")
        response = self.client.get("/search/?type=beat:til")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TIL beat")
        self.assertNotContains(response, "Release beat")

    def test_type_facet_shows_beat_subtype_labels(self):
        """The type facet in the template should show human-readable labels for beat subtypes."""
        BeatFactory(title="A release", beat_type="release")
        BeatFactory(title="A TIL", beat_type="til")
        response = self.client.get("/search/?q=")
        # The template should display human-readable labels, not raw beat:* keys
        self.assertContains(response, ">Release</a>")
        self.assertContains(response, ">TIL</a>")

    def test_selected_type_pill_shows_beat_subtype(self):
        """When filtering by beat:release, the selected filter pill should show the human-readable label."""
        BeatFactory(title="A release", beat_type="release")
        response = self.client.get("/search/?type=beat:release")
        self.assertContains(response, "Type: Release")

    def test_plain_type_beat_still_works(self):
        """?type=beat should still show all beats regardless of subtype."""
        BeatFactory(title="Release beat", beat_type="release")
        BeatFactory(title="TIL beat", beat_type="til")
        response = self.client.get("/search/?type=beat")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Release beat")
        self.assertContains(response, "TIL beat")

    def test_beat_subtype_with_search_query(self):
        """?type=beat:release&q=searchterm should filter by both."""
        BeatFactory(title="Searchable release", beat_type="release")
        BeatFactory(title="Other release", beat_type="release")
        BeatFactory(title="Searchable til", beat_type="til")
        response = self.client.get("/search/?type=beat:release&q=searchable")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Searchable release")
        self.assertNotContains(response, "Other release")
        self.assertNotContains(response, "Searchable til")

    def test_title_uses_beat_subtype_label(self):
        """The page title should reflect the beat subtype when filtered."""
        BeatFactory(title="A release", beat_type="release")
        response = self.client.get("/search/?type=beat:release")
        self.assertIn("Releases", response.context["title"])

    def test_all_beat_subtypes_in_type_counts(self):
        """All beat subtypes with results should appear in type_counts."""
        for beat_type in ["release", "til", "til_update", "research", "tool"]:
            BeatFactory(beat_type=beat_type)
        response = self.client.get("/search/?q=")
        type_counts = response.context["type_counts"]
        type_names = [t["type"] for t in type_counts]
        for beat_type in ["release", "til", "til_update", "research", "tool"]:
            self.assertIn(f"beat:{beat_type}", type_names)

    def test_beats_listing_page_still_works(self):
        """/elsewhere/ should still show all beats."""
        BeatFactory(title="Release beat", beat_type="release")
        BeatFactory(title="TIL beat", beat_type="til")
        response = self.client.get("/elsewhere/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Release beat")
        self.assertContains(response, "TIL beat")


class ImporterViewTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@b.com", "password")

    def test_importers_page_requires_login(self):
        response = self.client.get("/admin/importers/")
        assert response.status_code == 302

    def test_importers_page_renders(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/importers/")
        assert response.status_code == 200
        self.assertContains(response, "Beat Importers")
        self.assertContains(response, "Releases")
        self.assertContains(response, "Research")
        self.assertContains(response, "TILs")
        self.assertContains(response, "Tools")
        self.assertContains(response, "Museums")
        # Source URLs should be shown as links
        self.assertContains(response, "releases_cache.json")
        self.assertContains(response, "tools.json")
        self.assertContains(response, "museums.json")
        # Each importer has a draft checkbox
        self.assertContains(response, "Mark imported items as draft")
        self.assertContains(response, 'type="checkbox" class="draft-checkbox"')

    def test_api_run_importer_requires_login(self):
        response = self.client.post(
            "/api/run-importer/",
            json.dumps({"importer": "releases"}),
            content_type="application/json",
        )
        assert response.status_code == 302

    def test_api_run_importer_requires_post(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/api/run-importer/")
        assert response.status_code == 405

    def test_api_run_importer_rejects_unknown(self):
        self.client.login(username="admin", password="password")
        response = self.client.post(
            "/api/run-importer/",
            json.dumps({"importer": "nonexistent"}),
            content_type="application/json",
        )
        assert response.status_code == 400
        data = json.loads(response.content)
        assert data["error"] == "Unknown importer"

    def test_api_run_importer_rejects_invalid_json(self):
        self.client.login(username="admin", password="password")
        response = self.client.post(
            "/api/run-importer/",
            "not json",
            content_type="application/json",
        )
        assert response.status_code == 400

    def test_api_run_importer_releases(self):
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "my-repo": {
                "description": "First release",
                "repo": "my-repo",
                "repo_url": "https://github.com/simonw/my-repo",
                "total_releases": 1,
                "releases": [
                    {
                        "release": "1.0",
                        "published_at": "2025-01-15T10:00:00Z",
                        "published_day": "2025-01-15",
                        "url": "https://github.com/simonw/my-repo/releases/tag/1.0",
                    }
                ],
            }
        }
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with (
            patch("blog.importers.secrets.token_hex", return_value="feedfacecafebeef"),
            patch("blog.importers.httpx.get", return_value=mock_response) as mock_get,
        ):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "releases"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 1
        assert data["total"] == 1
        assert "my-repo 1.0" in data["items_html"]
        assert 'class="beat-label release"' in data["items_html"]
        mock_get.assert_called_once_with(
            "https://raw.githubusercontent.com/simonw/simonw/refs/heads/main/"
            "releases_cache.json?cb=feedfacecafebeef"
        )

    def _releases_mock_response(self):
        from unittest.mock import MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "my-repo": {
                "description": "First release",
                "releases": [
                    {
                        "release": "1.0",
                        "published_at": "2025-01-15T10:00:00Z",
                        "url": "https://github.com/simonw/my-repo/releases/tag/1.0",
                    }
                ],
            }
        }
        mock_response.raise_for_status = MagicMock()
        return mock_response

    def test_api_run_importer_defaults_to_not_draft(self):
        from unittest.mock import patch
        from blog.models import Beat

        self.client.login(username="admin", password="password")
        with patch(
            "blog.importers.httpx.get", return_value=self._releases_mock_response()
        ):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "releases"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        beat = Beat.objects.get(import_ref="release:my-repo:1.0")
        assert beat.is_draft is False
        # Results list links each item to its admin edit page
        data = json.loads(response.content)
        assert "/admin/blog/beat/{}/change/".format(beat.pk) in data["items_html"]

    def test_api_run_importer_marks_items_as_draft(self):
        from unittest.mock import patch
        from blog.models import Beat

        self.client.login(username="admin", password="password")
        with patch(
            "blog.importers.httpx.get", return_value=self._releases_mock_response()
        ):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "releases", "is_draft": True}),
                content_type="application/json",
            )
        assert response.status_code == 200
        beat = Beat.objects.get(import_ref="release:my-repo:1.0")
        assert beat.is_draft is True
        data = json.loads(response.content)
        assert 'class="beat-label draft"' in data["items_html"]

    def test_api_run_importer_research(self):
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.text = (
            "### [Test Project](https://github.com/simonw/research/tree/main/"
            "test-project) (2025-02-03 12:34)\n\n"
            "First paragraph with [a link](https://example.com/).\n\n"
            "Second paragraph."
        )
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with (
            patch("blog.importers.secrets.token_hex", return_value="ba5eba11c0ffee"),
            patch("blog.importers.httpx.get", return_value=mock_response) as mock_get,
        ):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "research"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 1
        assert data["total"] == 1
        assert "Test Project" in data["items_html"]
        assert 'class="beat-label research"' in data["items_html"]
        mock_get.assert_called_once_with(
            "https://raw.githubusercontent.com/simonw/research/refs/heads/main/"
            "README.md?cb=ba5eba11c0ffee"
        )

    def test_api_run_importer_research_draft_only_applies_to_new_items(self):
        from datetime import datetime, timezone
        from unittest.mock import patch, MagicMock

        from blog.factories import BeatFactory
        from blog.models import Beat

        existing_created = datetime(2025, 2, 1, 12, 34, tzinfo=timezone.utc)
        existing = BeatFactory(
            beat_type="research",
            title="Existing Project",
            url="https://github.com/simonw/research/tree/main/existing-project#readme",
            slug="existing-project",
            created=existing_created,
            import_ref="research:existing-project",
            commentary="Existing paragraph.",
            is_draft=False,
        )
        mock_response = MagicMock()
        mock_response.text = (
            "### [Existing Project](https://github.com/simonw/research/tree/main/"
            "existing-project) (2025-02-01 12:34)\n\n"
            "Existing paragraph.\n\n"
            "### [New Project](https://github.com/simonw/research/tree/main/"
            "new-project) (2025-02-02 12:34)\n\n"
            "New paragraph."
        )
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "research", "is_draft": True}),
                content_type="application/json",
            )

        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 1
        assert data["updated"] == 0
        assert data["skipped"] == 1

        existing.refresh_from_db()
        assert existing.is_draft is False

        new_beat = Beat.objects.get(import_ref="research:new-project")
        assert new_beat.is_draft is True
        assert "New Project" in data["items_html"]
        assert "Existing Project" not in data["items_html"]

    def test_api_run_importer_tools(self):
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = [
            {
                "filename": "test-tool.html",
                "title": "Test Tool",
                "slug": "test-tool",
                "created": "2025-03-01T12:00:00Z",
                "description": "A test tool",
            }
        ]
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "tools"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 1
        assert "Test Tool" in data["items_html"]

    def test_api_run_importer_shows_max_10_items(self):
        from unittest.mock import patch, MagicMock

        releases = {}
        for i in range(15):
            releases["repo-{}".format(i)] = {
                "description": "",
                "repo": "repo-{}".format(i),
                "repo_url": "https://github.com/simonw/repo-{}".format(i),
                "total_releases": 1,
                "releases": [
                    {
                        "release": "1.0",
                        "published_at": "2025-01-{}T10:00:00Z".format(15 + i),
                        "published_day": "2025-01-{}".format(15 + i),
                        "url": "https://github.com/simonw/repo-{}/releases/tag/1.0".format(
                            i
                        ),
                    }
                ],
            }

        mock_response = MagicMock()
        mock_response.json.return_value = releases
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "releases"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 15
        assert data["total"] == 15
        # items_html should only contain 10 items
        assert data["items_html"].count('class="beat segment"') == 10

    def test_api_run_importer_skips_unchanged(self):
        from unittest.mock import patch, MagicMock

        tool_data = [
            {
                "filename": "test-tool.html",
                "title": "Test Tool",
                "slug": "test-tool",
                "created": "2025-03-01T12:00:00Z",
                "description": "A test tool",
            }
        ]

        mock_response = MagicMock()
        mock_response.json.return_value = tool_data
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")

        # First run: creates the tool
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "tools"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 1
        assert data["updated"] == 0
        assert data["skipped"] == 0

        # Second run with same data: should skip
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "tools"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 0
        assert data["updated"] == 0
        assert data["skipped"] == 1
        assert data["total"] == 0  # no items to display

        # Third run with changed data: should update
        tool_data[0]["description"] = "Updated description"
        mock_response2 = MagicMock()
        mock_response2.json.return_value = tool_data
        mock_response2.raise_for_status = MagicMock()
        with patch("blog.importers.httpx.get", return_value=mock_response2):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "tools"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 0
        assert data["updated"] == 1
        assert data["skipped"] == 0
        assert data["total"] == 1

    def test_api_run_importer_museums(self):
        from unittest.mock import patch, MagicMock

        json_text = json.dumps(
            [
                {
                    "name": "Musée Mécanique",
                    "url": "https://www.niche-museums.com/1",
                    "address": "Pier 45, Fishermans Wharf, San Francisco, CA 94133",
                    "description": "A collection of antique arcade games.",
                    "created": "2019-10-23T21:32:12-07:00",
                },
                {
                    "name": "Bigfoot Discovery Museum",
                    "url": "https://www.niche-museums.com/2",
                    "address": "5497 Highway 9, Felton, CA 95018",
                    "description": "Dedicated to the search for Bigfoot.",
                    "created": "2019-10-23T21:32:12-07:00",
                },
            ]
        )

        mock_response = MagicMock()
        mock_response.text = json_text
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "museums"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 2
        assert data["total"] == 2
        assert "Musée Mécanique" in data["items_html"]
        assert 'class="beat-label museum"' in data["items_html"]

    def test_api_run_importer_museums_skips_no_url(self):
        from unittest.mock import patch, MagicMock

        json_text = json.dumps(
            [
                {
                    "name": "Museum Without URL",
                    "address": "Somewhere",
                    "description": "No URL provided.",
                    "created": "2019-10-23T21:32:12-07:00",
                },
                {
                    "name": "Museum With URL",
                    "url": "https://www.niche-museums.com/2",
                    "address": "Elsewhere",
                    "description": "Has a URL.",
                    "created": "2019-10-23T21:32:12-07:00",
                },
            ]
        )

        mock_response = MagicMock()
        mock_response.text = json_text
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "museums"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["created"] == 1

    def test_api_run_importer_museums_skips_unchanged(self):
        from unittest.mock import patch, MagicMock

        json_text = json.dumps(
            [
                {
                    "name": "Test Museum",
                    "url": "https://www.niche-museums.com/1",
                    "address": "123 Main St",
                    "description": "A test museum.",
                    "created": "2019-10-23T21:32:12-07:00",
                },
            ]
        )

        mock_response = MagicMock()
        mock_response.text = json_text
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")

        # First run: creates the museum
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "museums"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 1
        assert data["skipped"] == 0

        # Second run with same data: should skip
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "museums"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 0
        assert data["skipped"] == 1

    def test_admin_index_has_importers_link(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/")
        self.assertContains(response, "/admin/importers/")
        self.assertContains(response, "Beat Importers")

    def test_importers_page_lists_sightings(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/importers/")
        assert response.status_code == 200
        self.assertContains(response, "Sightings")
        self.assertContains(response, "clumps.json")

    def _sighting_clumps_fixture(self):
        return {
            "total_observations": 4,
            "total_clumps": 2,
            "clumps": [
                {
                    "id": 1,
                    "started_at": "2015-06-03T10:23:01-07:00",
                    "ended_at": "2015-06-03T10:23:01-07:00",
                    "observation_count": 1,
                    "location": {
                        "place_guess": "Abangares, Abangares, Guanacaste, CR",
                        "place_id": 29342,
                        "display_name": "Puntarenas, PU, CR",
                        "breadcrumb": [29342, 8579, 6924, 97394],
                    },
                    "species": [
                        {
                            "common_name": "Side-striped palm pit viper",
                            "scientific_name": "Bothriechis lateralis",
                            "count": 1,
                        }
                    ],
                    "observations": [
                        {
                            "id": 9687475,
                            "uri": "https://www.inaturalist.org/observations/9687475",
                            "taxon": {
                                "common_name": "Side-striped palm pit viper",
                                "scientific_name": "Bothriechis lateralis",
                            },
                            "photos": [
                                {
                                    "thumbnail_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/medium.jpg",
                                    "large_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/large.jpg",
                                    "original_dimensions": {
                                        "width": 2048,
                                        "height": 1152,
                                    },
                                }
                            ],
                        }
                    ],
                },
                {
                    "id": 2,
                    "started_at": "2024-03-14T09:15:00-07:00",
                    "ended_at": "2024-03-15T17:42:00-07:00",
                    "observation_count": 3,
                    "species": [
                        {
                            "common_name": "Common newt",
                            "scientific_name": "Lissotriton vulgaris",
                            "count": 2,
                        },
                        {
                            "common_name": "Mallard",
                            "scientific_name": "Anas platyrhynchos",
                            "count": 1,
                        },
                    ],
                    "observations": [
                        {
                            "id": 100,
                            "uri": "https://www.inaturalist.org/observations/100",
                            "taxon": {
                                "common_name": "Common newt",
                                "scientific_name": "Lissotriton vulgaris",
                            },
                            "photos": [
                                {
                                    "thumbnail_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/100/medium.jpg",
                                    "large_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/100/large.jpg",
                                }
                            ],
                        },
                        {
                            "id": 101,
                            "uri": "https://www.inaturalist.org/observations/101",
                            "taxon": {
                                "common_name": "Mallard",
                                "scientific_name": "Anas platyrhynchos",
                            },
                            "photos": [
                                {
                                    "thumbnail_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/101/medium.jpg",
                                    "large_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/101/large.jpg",
                                }
                            ],
                        },
                    ],
                },
            ],
        }

    def test_api_run_importer_sightings(self):
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = self._sighting_clumps_fixture()
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "sightings"}),
                content_type="application/json",
            )
        assert response.status_code == 200, response.content
        data = json.loads(response.content)
        assert data["created"] == 2
        assert data["total"] == 2
        assert 'class="beat-label sighting"' in data["items_html"]
        assert "Side-striped palm pit viper" in data["items_html"]

        from blog.models import Beat

        beat = Beat.objects.get(import_ref="sighting:1")
        assert beat.beat_type == "sighting"
        assert beat.url == "https://www.inaturalist.org/observations/9687475"
        # commentary is just species names, no observation count prefix
        assert beat.commentary == "Side-striped palm pit viper"
        # Metadata stores the data needed for gallery rendering
        md = beat.metadata
        assert md["started_at"] == "2015-06-03T10:23:01-07:00"
        assert md["ended_at"] == "2015-06-03T10:23:01-07:00"
        assert md["observation_count"] == 1
        assert md["location"]["display_name"] == "Puntarenas, PU, CR"
        assert md["location"]["place_id"] == 29342
        assert len(md["observations"]) == 1
        photo = md["observations"][0]["photos"][0]
        # small_url derived from thumbnail_url by replacing /medium.jpg -> /small.jpg
        assert photo["small_url"].endswith("/small.jpg")
        assert photo["large_url"].endswith("/large.jpg")
        # original_dimensions is captured so the gallery can lay out without
        # waiting for image loads
        assert photo["width"] == 2048
        assert photo["height"] == 1152

        beat2 = Beat.objects.get(import_ref="sighting:2")
        # Multi-species commentary, no observation count
        assert "Common newt" in beat2.commentary
        assert "Mallard" in beat2.commentary
        assert "observation" not in beat2.commentary.lower()
        # Clumps without a location key don't get one in metadata
        assert "location" not in beat2.metadata
        # Photos without original_dimensions don't gain width/height keys
        photo2 = beat2.metadata["observations"][0]["photos"][0]
        assert "width" not in photo2
        assert "height" not in photo2

    def test_api_run_importer_sightings_skips_unchanged(self):
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = self._sighting_clumps_fixture()
        mock_response.raise_for_status = MagicMock()

        self.client.login(username="admin", password="password")
        with patch("blog.importers.httpx.get", return_value=mock_response):
            self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "sightings"}),
                content_type="application/json",
            )
        with patch("blog.importers.httpx.get", return_value=mock_response):
            response = self.client.post(
                "/api/run-importer/",
                json.dumps({"importer": "sightings"}),
                content_type="application/json",
            )
        data = json.loads(response.content)
        assert data["created"] == 0
        assert data["updated"] == 0
        assert data["skipped"] == 2

    def test_sighting_renders_captioned_image_gallery_in_mixed_list(self):
        from django.template.loader import render_to_string
        from blog.factories import BeatFactory

        beat = BeatFactory(
            beat_type="sighting",
            title="Side-striped palm pit viper",
            url="https://www.inaturalist.org/observations/9687475",
            commentary="Side-striped palm pit viper",
            metadata={
                "started_at": "2015-06-03T10:23:01-07:00",
                "ended_at": "2015-06-03T10:23:01-07:00",
                "observation_count": 1,
                "species": [],
                "location": {"display_name": "Puntarenas, PU, CR"},
                "observations": [
                    {
                        "uri": "https://www.inaturalist.org/observations/9687475",
                        "common_name": "Side-striped palm pit viper",
                        "scientific_name": "Bothriechis lateralis",
                        "photos": [
                            {
                                "small_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/small.jpg",
                                "large_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/large.jpg",
                                "width": 2048,
                                "height": 1152,
                            },
                            {
                                "small_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245174/small.jpg",
                                "large_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/13245174/large.jpg",
                            },
                        ],
                    }
                ],
            },
        )
        html = render_to_string(
            "includes/blog_mixed_list.html",
            {"items": [{"type": "beat", "obj": beat}]},
        )
        assert "<captioned-image-gallery" in html
        assert (
            "https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/small.jpg"
            in html
        )
        assert (
            'href="https://inaturalist-open-data.s3.amazonaws.com/photos/13245173/original.jpg"'
            in html
        )
        # figcaption with link to the observation
        assert "https://www.inaturalist.org/observations/9687475" in html
        assert 'class="beat-label sighting"' in html
        # Photos with dimensions emit data-width / data-height so the gallery
        # can lay out without waiting for image loads
        assert 'data-width="2048"' in html
        assert 'data-height="1152"' in html
        # Photos without dimensions don't get the attributes
        assert (
            'src="https://inaturalist-open-data.s3.amazonaws.com/photos/13245174/small.jpg" alt="Side-striped palm pit viper" loading="lazy">'
            in html
        )
        # Location display name appears inline with the species commentary
        assert (
            '<span class="beat-commit">&mdash; Side-striped palm pit viper, in Puntarenas, PU, CR</span>'
            in html
        )

    def test_single_photo_sighting_uses_large_url_for_thumbnail(self):
        """A sighting with exactly one photo renders the large variant as the
        <img src> so the enlarged single-image layout is not upscaled; the
        thumbnail stays large even when the lightbox uses an original."""
        from django.template.loader import render_to_string
        from blog.factories import BeatFactory

        beat = BeatFactory(
            beat_type="sighting",
            title="Surf Scoter",
            url="https://www.inaturalist.org/observations/9687475",
            commentary="Surf Scoter",
            metadata={
                "started_at": "2026-05-20T17:28:00-07:00",
                "ended_at": "2026-05-20T17:28:00-07:00",
                "observation_count": 1,
                "species": [],
                "observations": [
                    {
                        "uri": "https://www.inaturalist.org/observations/9687475",
                        "common_name": "Surf Scoter",
                        "scientific_name": "Melanitta perspicillata",
                        "photos": [
                            {
                                "small_url": "https://example.com/photos/1/small.jpg",
                                "large_url": "https://example.com/photos/1/large.jpg",
                                "width": 2048,
                                "height": 1152,
                            },
                        ],
                    }
                ],
            },
        )
        assert beat.sighting_photo_count() == 1
        html = render_to_string(
            "includes/blog_mixed_list.html",
            {"items": [{"type": "beat", "obj": beat}]},
        )
        # Single photo: <img src> uses the large variant, not the small one
        assert (
            'src="https://example.com/photos/1/large.jpg" alt="Surf Scoter" loading="lazy"'
            in html
        )
        assert "https://example.com/photos/1/small.jpg" not in html

    def test_sighting_commentary_with_location(self):
        from blog.factories import BeatFactory

        with_both = BeatFactory(
            beat_type="sighting",
            commentary="Common newt, Mallard",
            metadata={"location": {"display_name": "Monterey Bay Area, CA, US"}},
        )
        assert (
            with_both.sighting_commentary_with_location()
            == "Common newt, Mallard, in Monterey Bay Area, CA, US"
        )

        location_only = BeatFactory(
            beat_type="sighting",
            commentary="",
            metadata={"location": {"display_name": "Isle of Wight, England, GB"}},
        )
        assert (
            location_only.sighting_commentary_with_location()
            == "in Isle of Wight, England, GB"
        )

        commentary_only = BeatFactory(
            beat_type="sighting",
            commentary="Mallard",
            metadata={},
        )
        assert commentary_only.sighting_commentary_with_location() == "Mallard"

    def test_sighting_time_range_same_time(self):
        from blog.factories import BeatFactory

        beat = BeatFactory(
            beat_type="sighting",
            metadata={
                "started_at": "2015-06-03T10:23:01-07:00",
                "ended_at": "2015-06-03T10:23:01-07:00",
            },
        )
        # No dash for a single moment
        result = beat.sighting_time_range()
        assert "10:23" in result
        assert "–" not in result and " - " not in result

    def test_sighting_time_range_same_day(self):
        from blog.factories import BeatFactory

        beat = BeatFactory(
            beat_type="sighting",
            metadata={
                "started_at": "2024-03-14T09:15:00-07:00",
                "ended_at": "2024-03-14T17:42:00-07:00",
            },
        )
        result = beat.sighting_time_range()
        assert "9:15" in result
        assert "5:42" in result
        # En-dash separator
        assert "–" in result

    def test_sighting_time_range_cross_day(self):
        from blog.factories import BeatFactory

        beat = BeatFactory(
            beat_type="sighting",
            metadata={
                "started_at": "2024-03-14T09:15:00-07:00",
                "ended_at": "2024-03-15T17:42:00-07:00",
            },
        )
        result = beat.sighting_time_range()
        assert "9:15" in result
        # Date for the end portion (Mar)
        assert "Mar" in result
        assert "5:42" in result

    def test_base_html_loads_captioned_image_gallery(self):
        path = "templates/base.html"
        with open(path) as f:
            contents = f.read()
        assert "captioned-image-gallery" in contents
        assert "/static/captioned-image-gallery.js" in contents


class SightingsListingAndFeedTests(TransactionTestCase):
    def _make_sighting(self, **overrides):
        defaults = dict(
            beat_type="sighting",
            title="Side-striped palm pit viper",
            url="https://www.inaturalist.org/observations/9687475",
            commentary="Side-striped palm pit viper",
            slug="sighting-208",
            created=datetime.datetime(2026, 5, 2, 10, 23, tzinfo=datetime.timezone.utc),
            metadata={
                "started_at": "2026-05-02T10:23:01-07:00",
                "ended_at": "2026-05-02T10:23:01-07:00",
                "observation_count": 1,
                "species": [],
                "location": {"display_name": "Puntarenas, PU, CR"},
                "observations": [
                    {
                        "uri": "https://www.inaturalist.org/observations/9687475",
                        "common_name": "Side-striped palm pit viper",
                        "scientific_name": "Bothriechis lateralis",
                        "photos": [
                            {
                                "small_url": "https://example.com/photos/1/small.jpg",
                                "large_url": "https://example.com/photos/1/large.jpg",
                            }
                        ],
                    }
                ],
            },
        )
        defaults.update(overrides)
        return BeatFactory(**defaults)

    def test_sightings_listing_page_title_is_sightings(self):
        self._make_sighting()
        response = self.client.get("/elsewhere/sighting/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Sightings", response.context["title"])
        self.assertContains(response, "<title>Sightings</title>")
        self.assertContains(response, "<h2>Sightings</h2>")

    def test_sightings_atom_feed_title_is_plural(self):
        self._make_sighting()
        response = self.client.get("/atom/beats/sighting/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        title = root.find("atom:title", ns).text
        self.assertEqual(title, "Simon Willison's Weblog: Sightings")

    def test_sightings_atom_feed_links_to_sighting_page(self):
        beat = self._make_sighting()
        response = self.client.get("/atom/beats/sighting/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        link = entry.find("atom:link", ns).get("href")
        self.assertEqual(
            link,
            "https://simonwillison.net" + beat.get_absolute_url(),
        )
        # And not the external iNaturalist URL
        self.assertNotIn("inaturalist.org", link)

    def test_sightings_atom_feed_embeds_images(self):
        self._make_sighting()
        response = self.client.get("/atom/beats/sighting/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        summary = root.find("atom:entry", ns).find("atom:summary", ns).text
        self.assertIn("https://example.com/photos/1/large.jpg", summary)
        self.assertIn("<img", summary)
        # Location display_name from metadata is rendered alongside commentary
        self.assertIn("in Puntarenas, PU, CR", summary)

    def test_combined_beats_feed_links_sighting_to_sighting_page(self):
        """The /atom/beats/ feed should also link sightings to their sighting page."""
        beat = self._make_sighting()
        response = self.client.get("/atom/beats/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        link = entry.find("atom:link", ns).get("href")
        self.assertIn(beat.get_absolute_url(), link)
        self.assertNotIn("inaturalist.org", link)

    def test_combined_beats_feed_non_sighting_still_links_external(self):
        """Non-sighting beats in /atom/beats/ should still use the external URL."""
        BeatFactory(
            beat_type="release",
            title="llm-anthropic 0.24",
            url="https://github.com/simonw/llm-anthropic/releases/tag/0.24",
        )
        response = self.client.get("/atom/beats/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        link = entry.find("atom:link", ns).get("href")
        self.assertEqual(
            link,
            "https://github.com/simonw/llm-anthropic/releases/tag/0.24",
        )

    def test_everything_feed_excludes_sightings_without_notes(self):
        """Sightings without a note must not appear in /atom/everything/."""
        # Need a non-beat item so the feed isn't empty
        EntryFactory(title="An entry")
        self._make_sighting(note="")
        response = self.client.get("/atom/everything/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Side-striped palm pit viper")

    def test_everything_feed_includes_sightings_with_notes(self):
        """Sightings with a note should appear in /atom/everything/ rendered
        with embedded images and a link to the sighting page."""
        EntryFactory(title="An entry")
        beat = self._make_sighting(note="Found this beautiful snake on a hike.")
        response = self.client.get("/atom/everything/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns)
        sighting_entry = next(
            e
            for e in entries
            if "sighting" in (e.find("atom:link", ns).get("href") or "")
        )
        link = sighting_entry.find("atom:link", ns).get("href")
        # Link to the sighting page, not the iNaturalist URL
        self.assertIn(beat.get_absolute_url(), link)
        self.assertNotIn("inaturalist.org", link)
        # Embedded image
        summary = sighting_entry.find("atom:summary", ns).text
        self.assertIn("https://example.com/photos/1/large.jpg", summary)
        self.assertIn("<img", summary)
        # The note is also rendered
        self.assertIn("Found this beautiful snake", summary)


class BeatAdminTests(TransactionTestCase):
    def setUp(self):
        admin = User.objects.create_superuser("admin", "a@example.com", "password")
        self.client.force_login(admin)

    def test_add_prefills_created_from_query_string(self):
        expected = datetime.datetime(2026, 9, 21, 18, 40, tzinfo=datetime.timezone.utc)
        cases = [
            (str(int(expected.timestamp())), expected),
            ("0", datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)),
            (
                "-1",
                datetime.datetime(
                    1969, 12, 31, 23, 59, 59, tzinfo=datetime.timezone.utc
                ),
            ),
        ]
        for value, expected in cases:
            with self.subTest(created=value):
                response = self.client.get("/admin/blog/beat/add/", {"created": value})
                self.assertEqual(response.status_code, 200)
                form = response.context["adminform"].form
                self.assertEqual(form.initial["created"], expected)
                self.assertContains(
                    response, 'value="{}"'.format(expected.strftime("%Y-%m-%d"))
                )
                self.assertContains(
                    response, 'value="{}"'.format(expected.strftime("%H:%M:%S"))
                )

    def test_changelist_filters_by_note_empty(self):
        with_note = BeatFactory(note="Has a note")
        without_note = BeatFactory(note="")
        for value, expected in (("1", [without_note]), ("0", [with_note])):
            with self.subTest(note__isempty=value):
                response = self.client.get(
                    "/admin/blog/beat/", {"note__isempty": value}
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["cl"].result_list), expected)

    def test_add_ignores_invalid_created_query_string(self):
        for value in (
            "",
            "invalid",
            "2026-09-21T18:40:00Z",
            "999999999999999999999999",
            "1.5",
        ):
            with self.subTest(created=value):
                before = timezone.now()
                response = self.client.get("/admin/blog/beat/add/", {"created": value})
                self.assertEqual(response.status_code, 200)
                form = response.context["adminform"].form
                self.assertNotIn("created", form.initial)
                self.assertGreaterEqual(form.instance.created, before)
                self.assertLessEqual(form.instance.created, timezone.now())

    def test_add_prefills_metadata_from_query_string(self):
        metadata = {
            "thread_url": "https://news.ycombinator.com/item?id=49779329",
            "comment_site": "Hacker News",
        }
        initial = {
            "beat_type": "comment",
            "created": "1790016000",
            "slug": "hn-1234",
            "title": "Title of post",
            "url": "https://news.ycombinator.com/item?id=49779329#49779718",
            "note": "body-of-comment",
            "metadata": json.dumps(metadata),
        }
        response = self.client.get("/admin/blog/beat/add/", initial)
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(json.loads(form["metadata"].value()), metadata)
        for name in ("beat_type", "slug", "title", "url", "note"):
            self.assertEqual(form[name].value(), initial[name])
        self.assertEqual(form["comment_site"].value(), metadata["comment_site"])
        self.assertEqual(form["comment_thread_url"].value(), metadata["thread_url"])

        # Submit the prefilled values, as the browser does, and check the saved JSON.
        data = {name: form[name].value() for name in initial if name != "created"}
        created = form["created"].value()
        data.update(
            created_0=created.strftime("%Y-%m-%d"),
            created_1=created.strftime("%H:%M:%S"),
            comment_site=form["comment_site"].value(),
            comment_thread_url=form["comment_thread_url"].value(),
        )
        response = self.client.post("/admin/blog/beat/add/", data)
        self.assertEqual(response.status_code, 302)
        from blog.models import Beat

        beat = Beat.objects.get(slug="hn-1234")
        self.assertEqual(beat.metadata, metadata)
        self.assertEqual(beat.beat_type, "comment")
        self.assertEqual(
            beat.created,
            datetime.datetime(2026, 9, 21, 18, 40, tzinfo=datetime.timezone.utc),
        )

    def test_explicit_comment_initial_values_override_metadata(self):
        response = self.client.get(
            "/admin/blog/beat/add/",
            {
                "metadata": json.dumps(
                    {"comment_site": "Hacker News", "thread_url": "https://example.com"}
                ),
                "comment_site": "Another site",
                "comment_thread_url": "https://example.com/another-thread",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(form["comment_site"].value(), "Another site")
        self.assertEqual(
            form["comment_thread_url"].value(), "https://example.com/another-thread"
        )

    def test_add_with_non_object_metadata(self):
        for metadata in (None, [], "text", 1):
            with self.subTest(metadata=metadata):
                response = self.client.get(
                    "/admin/blog/beat/add/", {"metadata": json.dumps(metadata)}
                )
                self.assertEqual(response.status_code, 200)
                form = response.context["adminform"].form
                self.assertEqual(form["comment_site"].value(), "")
                self.assertEqual(form["comment_thread_url"].value(), "")

    def test_add_with_invalid_metadata_query_string(self):
        response = self.client.get(
            "/admin/blog/beat/add/", {"metadata": "{invalid json"}
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(form.initial["metadata"], "{invalid json")

    def test_add_without_metadata_query_string(self):
        response = self.client.get("/admin/blog/beat/add/")
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(json.loads(form["metadata"].value()), {})


class CommentBeatTests(TransactionTestCase):
    FAVICON_URL = (
        "https://www.google.com/s2/favicons?domain=news.ycombinator.com&sz=128"
    )

    def test_helpers_use_metadata(self):
        beat = CommentBeatFactory()
        self.assertEqual(beat.comment_site(), "Hacker News")
        self.assertEqual(
            beat.comment_thread_url(), "https://news.ycombinator.com/item?id=100"
        )
        self.assertEqual(beat.comment_favicon_url(), self.FAVICON_URL)

    def test_helpers_fall_back_without_metadata(self):
        beat = CommentBeatFactory(
            url="https://www.example.com/thread/1#comment-2", metadata={}
        )
        self.assertEqual(beat.comment_site(), "example.com")
        self.assertEqual(
            beat.comment_thread_url(), "https://www.example.com/thread/1#comment-2"
        )
        self.assertEqual(
            beat.comment_favicon_url(),
            "https://www.google.com/s2/favicons?domain=example.com&sz=128",
        )

    def test_favicon_url_empty_without_domain(self):
        beat = CommentBeatFactory(url="not-a-url", metadata={})
        self.assertEqual(beat.comment_favicon_url(), "")

    def test_homepage_rendering(self):
        beat = CommentBeatFactory(commentary="In response to a question about prices")
        response = self.client.get("/")
        # Renders like a note: full comment text, with the badge in the bar
        self.assertContains(response, "note segment beat-comment")
        self.assertContains(response, "beat-label comment")
        # Commentary appears above as visually distinct context
        self.assertContains(
            response,
            '<p class="comment-context">In response to a question about prices</p>',
            html=True,
        )
        self.assertContains(
            response, "This is the <strong>full text</strong> of the comment"
        )
        # The source bar links the comment permalink, the thread and the site
        self.assertContains(response, "comment-source-bar")
        self.assertContains(
            response, '<a href="{}">My comment</a>'.format(beat.url), html=True
        )
        self.assertContains(
            response,
            '<a href="https://news.ycombinator.com/item?id=100">{}</a>'.format(
                beat.title
            ),
            html=True,
        )
        self.assertContains(response, "Hacker News")
        self.assertContains(response, self.FAVICON_URL.replace("&", "&amp;"))

    def test_detail_page_rendering(self):
        beat = CommentBeatFactory()
        response = self.client.get(beat.get_absolute_url())
        self.assertContains(
            response, "This is the <strong>full text</strong> of the comment"
        )
        self.assertContains(response, "comment-source-bar")
        self.assertContains(response, "beat-label comment")
        self.assertContains(
            response, '<a href="{}">My comment</a>'.format(beat.url), html=True
        )
        self.assertContains(
            response,
            '<a href="https://news.ycombinator.com/item?id=100">{}</a>'.format(
                beat.title
            ),
            html=True,
        )
        self.assertContains(response, "Hacker News")
        self.assertContains(response, self.FAVICON_URL.replace("&", "&amp;"))

    def test_commentary_is_optional_in_rendering(self):
        beat = CommentBeatFactory(commentary="")
        response = self.client.get(beat.get_absolute_url())
        self.assertNotContains(response, "comment-context")

    def test_beats_feed_links_to_comment_permalink(self):
        beat = CommentBeatFactory(commentary="Some context")
        response = self.client.get("/atom/beats/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        link = entry.find("atom:link", ns).get("href")
        self.assertEqual(link, beat.url)
        summary = entry.find("atom:summary", ns).text
        self.assertIn("<em>Some context</em>", summary)
        self.assertIn("full text</strong> of the comment", summary)
        self.assertIn("My comment", summary)
        self.assertIn("https://news.ycombinator.com/item?id=100", summary)
        self.assertIn("Hacker News", summary)

    def test_comment_beats_feed_title_is_plural(self):
        CommentBeatFactory()
        response = self.client.get("/atom/beats/comment/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        title = root.find("atom:title", ns).text
        self.assertEqual(title, "Simon Willison's Weblog: Comments")

    def test_everything_feed_includes_comments_with_notes(self):
        EntryFactory(title="An entry")
        beat = CommentBeatFactory(note="Some extra context on my comment.")
        response = self.client.get("/atom/everything/")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns)
        comment_entry = next(
            e
            for e in entries
            if beat.get_absolute_url() in (e.find("atom:link", ns).get("href") or "")
        )
        summary = comment_entry.find("atom:summary", ns).text
        self.assertIn("My comment", summary)
        self.assertIn("https://news.ycombinator.com/item?id=100", summary)
        self.assertIn("Some extra context on my comment.", summary)

    def _form_data(self, **overrides):
        data = dict(
            beat_type="comment",
            title="Show HN: An example thread",
            url="https://news.ycombinator.com/item?id=100#c200",
            slug="example-thread",
            created="2026-08-01 12:00:00",
            commentary="",
            note="",
            metadata="{}",
            comment_site="Hacker News",
            comment_thread_url="https://news.ycombinator.com/item?id=100",
        )
        data.update(overrides)
        return data

    def test_admin_form_writes_metadata(self):
        from blog.admin import BeatAdminForm

        form = BeatAdminForm(data=self._form_data())
        self.assertTrue(form.is_valid(), form.errors)
        beat = form.save()
        self.assertEqual(
            beat.metadata,
            {
                "comment_site": "Hacker News",
                "thread_url": "https://news.ycombinator.com/item?id=100",
            },
        )

    def test_admin_form_requires_comment_fields(self):
        from blog.admin import BeatAdminForm

        form = BeatAdminForm(
            data=self._form_data(comment_site="", comment_thread_url="")
        )
        self.assertFalse(form.is_valid())
        self.assertIn("comment_site", form.errors)
        self.assertIn("comment_thread_url", form.errors)

    def test_admin_form_fields_optional_for_other_types(self):
        from blog.admin import BeatAdminForm

        form = BeatAdminForm(
            data=self._form_data(
                beat_type="release", comment_site="", comment_thread_url=""
            )
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_admin_form_initial_values_from_metadata(self):
        from blog.admin import BeatAdminForm

        beat = CommentBeatFactory()
        form = BeatAdminForm(instance=beat)
        self.assertEqual(form.fields["comment_site"].initial, "Hacker News")
        self.assertEqual(
            form.fields["comment_thread_url"].initial,
            "https://news.ycombinator.com/item?id=100",
        )


class SponsorMessageTests(TransactionTestCase):
    def test_no_sponsor_message_no_banner(self):
        EntryFactory()
        response = self.client.get("/")
        self.assertNotContains(response, 'id="sponsored-banner"')

    def test_active_sponsor_message_shows_banner(self):
        SponsorMessageFactory(
            name="Acme Corp",
            message="Build faster with Acme.",
            learn_more_url="https://acme.example.com/",
            color_scheme="ocean",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(response, "Acme Corp")
        self.assertContains(response, "Build faster with Acme.")
        self.assertContains(response, "https://acme.example.com/")
        self.assertContains(response, "sponsor-scheme-ocean")

    def test_sponsor_message_renders_markdown(self):
        SponsorMessageFactory(
            message="Build **faster** with [Acme](https://acme.example.com/docs/).",
        )
        EntryFactory()

        response = self.client.get("/")

        self.assertContains(response, "Build <strong>faster</strong> with")
        self.assertContains(
            response,
            '<a href="https://acme.example.com/docs/">Acme</a>.',
        )
        self.assertNotContains(response, "<p>Build")

    def test_custom_markdown_message_without_learn_more(self):
        SponsorMessageFactory(
            name="Product X",
            message="Agents can't see production. "
            "[Read the blog](https://example.com/) to see how.",
            learn_more_url="",
            learn_more_label="",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(
            response,
            "</strong> Product X &mdash; Agents can't see production. "
            '<a href="https://example.com/">Read the blog</a> to see how.',
            html=False,
        )
        self.assertNotContains(response, 'rel="sponsored noopener"')
        self.assertNotContains(response, "sponsor-learn-more-label")

    def test_learn_more_label_requires_url(self):
        message = SponsorMessageFactory.build(
            learn_more_url="", learn_more_label="Try it free"
        )
        with self.assertRaises(ValidationError) as cm:
            message.full_clean()
        self.assertIn("learn_more_url", cm.exception.message_dict)
        SponsorMessageFactory.build(learn_more_url="", learn_more_label="").full_clean()

    def test_inactive_sponsor_message_hidden(self):
        SponsorMessageFactory(is_active=False, name="Hidden Sponsor")
        EntryFactory()
        response = self.client.get("/")
        self.assertNotContains(response, "Hidden Sponsor")

    def test_expired_sponsor_message_hidden(self):
        SponsorMessageFactory(
            name="Expired Sponsor",
            display_from=timezone.now() - timedelta(days=30),
            display_until=timezone.now() - timedelta(days=1),
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertNotContains(response, "Expired Sponsor")

    def test_future_sponsor_message_hidden(self):
        SponsorMessageFactory(
            name="Future Sponsor",
            display_from=timezone.now() + timedelta(days=1),
            display_until=timezone.now() + timedelta(days=30),
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertNotContains(response, "Future Sponsor")

    def test_highest_pk_selected(self):
        SponsorMessageFactory(name="First Sponsor", color_scheme="warm")
        SponsorMessageFactory(name="Second Sponsor", color_scheme="sage")
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(response, "Second Sponsor")
        self.assertNotContains(response, "First Sponsor")

    def test_banner_on_smallhead_pages(self):
        SponsorMessageFactory(name="Detail Sponsor")
        entry = EntryFactory()
        response = self.client.get(entry.get_absolute_url())
        self.assertContains(response, "Detail Sponsor")

    def test_banner_always_visible_no_display_none(self):
        SponsorMessageFactory(name="Visible Sponsor", color_scheme="sage")
        EntryFactory()
        response = self.client.get("/")
        content = response.content.decode()
        self.assertIn('id="sponsored-banner"', content)
        # Banner should not be hidden with display:none
        idx = content.index('id="sponsored-banner"')
        banner_tag = content[content.rfind("<", 0, idx) : content.index(">", idx) + 1]
        self.assertNotIn("display:none", banner_tag)
        self.assertNotIn("display: none", banner_tag)

    def test_about_sponsor_preview_no_active_message(self):
        response = self.client.get("/about/?sponsor-preview=1")
        self.assertEqual(response.status_code, 200)

    def test_empty_learn_more_label_name_is_link(self):
        SponsorMessageFactory(
            name="WorkOS",
            message="The infrastructure fast-growing B2B companies use.",
            learn_more_url="https://workos.example.com/",
            learn_more_label="",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(
            response,
            '<a href="https://workos.example.com/" rel="sponsored noopener" '
            'target="_blank">WorkOS</a>',
        )
        self.assertNotContains(response, ">Learn more</a>")

    def test_learn_more_label_custom(self):
        SponsorMessageFactory(
            name="Custom Label Sponsor",
            learn_more_label="Try it free",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(response, 'class="sponsor-learn-more-label"')
        self.assertContains(response, ">Try it free</a>")
        self.assertNotContains(response, ">Learn more</a>")

    def test_learn_more_label_trailing_period_outside_link(self):
        SponsorMessageFactory(
            name="Period Sponsor",
            learn_more_label="Try it free.",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(response, ">Try it free</a>.")
        self.assertNotContains(response, ">Try it free.</a>")

    def test_learn_more_label_no_trailing_period(self):
        SponsorMessageFactory(
            name="No Period Sponsor",
            learn_more_label="Try it free",
        )
        EntryFactory()
        response = self.client.get("/")
        self.assertContains(response, ">Try it free</a>")
        self.assertNotContains(response, "</a>.")


class GuideTests(TransactionTestCase):
    def test_guide_index(self):
        guide = GuideFactory(title="Test Guide", description="A test guide")
        ChapterFactory(guide=guide, title="Chapter 1", order=1)
        ChapterFactory(guide=guide, title="Chapter 2", order=2)
        response = self.client.get("/guides/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test Guide")
        self.assertContains(response, "2 chapters")

    def test_guide_index_hides_drafts(self):
        GuideFactory(title="Published Guide")
        GuideFactory(title="Draft Guide", is_draft=True)
        response = self.client.get("/guides/")
        self.assertContains(response, "Published Guide")
        self.assertNotContains(response, "Draft Guide")

    def test_guide_detail(self):
        guide = GuideFactory(
            title="My Guide", slug="my-guide", description="Guide desc"
        )
        ch1 = ChapterFactory(guide=guide, title="First Chapter", slug="first", order=1)
        ch2 = ChapterFactory(
            guide=guide, title="Second Chapter", slug="second", order=2
        )
        response = self.client.get("/guides/my-guide/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My Guide")
        self.assertContains(response, "First Chapter")
        self.assertContains(response, "Second Chapter")

    def test_guide_detail_hides_draft_chapters(self):
        guide = GuideFactory(slug="g1")
        ChapterFactory(guide=guide, title="Visible Chapter", slug="visible", order=1)
        ChapterFactory(
            guide=guide, title="Draft Chapter", slug="draft", order=2, is_draft=True
        )
        response = self.client.get("/guides/g1/")
        self.assertContains(response, "Visible Chapter")
        self.assertNotContains(response, "Draft Chapter")

    def test_draft_guide_404_for_anonymous(self):
        GuideFactory(slug="draft-guide", is_draft=True)
        response = self.client.get("/guides/draft-guide/")
        self.assertEqual(response.status_code, 404)

    def test_draft_guide_visible_for_staff(self):
        User.objects.create_superuser("admin", "admin@example.com", "password")
        self.client.login(username="admin", password="password")
        GuideFactory(slug="draft-guide", title="Secret Guide", is_draft=True)
        response = self.client.get("/guides/draft-guide/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Secret Guide")

    def test_chapter_detail(self):
        guide = GuideFactory(slug="g2")
        ChapterFactory(
            guide=guide,
            title="My Chapter",
            slug="my-chapter",
            body="**bold text**",
            order=1,
        )
        response = self.client.get("/guides/g2/my-chapter/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My Chapter")
        self.assertContains(response, "<strong>bold text</strong>")

    def test_draft_chapter_404_for_anonymous(self):
        guide = GuideFactory(slug="g3")
        ChapterFactory(guide=guide, slug="draft-ch", is_draft=True)
        response = self.client.get("/guides/g3/draft-ch/")
        self.assertEqual(response.status_code, 404)

    def test_draft_chapter_visible_for_staff(self):
        User.objects.create_superuser("admin", "admin@example.com", "password")
        self.client.login(username="admin", password="password")
        guide = GuideFactory(slug="g4")
        ChapterFactory(guide=guide, slug="draft-ch", title="Draft Ch", is_draft=True)
        response = self.client.get("/guides/g4/draft-ch/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Draft Ch")

    def test_chapter_ordering(self):
        guide = GuideFactory(slug="g5", description="")
        ChapterFactory(guide=guide, title="Xalpha", slug="second", order=2)
        ChapterFactory(guide=guide, title="Xbravo", slug="first", order=1)
        ChapterFactory(guide=guide, title="Xcharlie", slug="third", order=3)
        response = self.client.get("/guides/g5/")
        content = response.content.decode()
        first_pos = content.index("Xbravo")
        second_pos = content.index("Xalpha")
        third_pos = content.index("Xcharlie")
        self.assertLess(first_pos, second_pos)
        self.assertLess(second_pos, third_pos)

    def test_chapter_navigation(self):
        guide = GuideFactory(slug="g6")
        ChapterFactory(guide=guide, title="Ch 1", slug="ch-1", order=1)
        ChapterFactory(guide=guide, title="Ch 2", slug="ch-2", order=2)
        ChapterFactory(guide=guide, title="Ch 3", slug="ch-3", order=3)
        # First chapter: no previous, has next
        response = self.client.get("/guides/g6/ch-1/")
        self.assertNotContains(response, "Ch 0")
        self.assertContains(response, "Ch 2")
        # Middle chapter: has both
        response = self.client.get("/guides/g6/ch-2/")
        self.assertContains(response, "Ch 1")
        self.assertContains(response, "Ch 3")
        # Last chapter: has previous, no next
        response = self.client.get("/guides/g6/ch-3/")
        self.assertContains(response, "Ch 2")

    def test_chapter_navigation_skips_draft_chapters(self):
        """Next/previous links on non-draft chapter pages should skip draft chapters."""
        guide = GuideFactory(slug="g-nav-draft")
        ChapterFactory(guide=guide, title="Ch 1", slug="ch-1", order=1)
        ChapterFactory(
            guide=guide, title="Ch 2 Draft", slug="ch-2", order=2, is_draft=True
        )
        ChapterFactory(guide=guide, title="Ch 3", slug="ch-3", order=3)
        # Ch 1 should link to Ch 3 (skipping draft Ch 2)
        response = self.client.get("/guides/g-nav-draft/ch-1/")
        self.assertContains(response, "Ch 3")
        self.assertNotContains(response, "Ch 2 Draft")
        # Ch 3 should link back to Ch 1 (skipping draft Ch 2)
        response = self.client.get("/guides/g-nav-draft/ch-3/")
        self.assertContains(response, "Ch 1")
        self.assertNotContains(response, "Ch 2 Draft")

    def test_chapter_navigation_skips_drafts_for_staff(self):
        """Staff viewing a non-draft chapter should also skip drafts in navigation."""
        from django.contrib.auth.models import User

        User.objects.create_superuser("navstaff", "s@s.com", "pass")
        self.client.login(username="navstaff", password="pass")
        guide = GuideFactory(slug="g-nav-staff")
        ChapterFactory(guide=guide, title="Ch A", slug="ch-a", order=1)
        ChapterFactory(
            guide=guide, title="Ch B Draft", slug="ch-b", order=2, is_draft=True
        )
        ChapterFactory(guide=guide, title="Ch C", slug="ch-c", order=3)
        # Staff on non-draft Ch A: next should be Ch C, not draft Ch B
        response = self.client.get("/guides/g-nav-staff/ch-a/")
        self.assertContains(response, "Ch C")
        self.assertNotContains(response, "Ch B Draft")
        # Staff on non-draft Ch C: previous should be Ch A
        response = self.client.get("/guides/g-nav-staff/ch-c/")
        self.assertContains(response, "Ch A")
        self.assertNotContains(response, "Ch B Draft")

    def test_chapter_in_draft_guide_404(self):
        guide = GuideFactory(slug="draft-g", is_draft=True)
        ChapterFactory(guide=guide, slug="ch1")
        response = self.client.get("/guides/draft-g/ch1/")
        self.assertEqual(response.status_code, 404)

    def test_guide_get_absolute_url(self):
        guide = GuideFactory(slug="test-guide")
        self.assertEqual(guide.get_absolute_url(), "/guides/test-guide/")

    def test_chapter_get_absolute_url(self):
        guide = GuideFactory(slug="test-guide")
        chapter = ChapterFactory(guide=guide, slug="test-chapter")
        self.assertEqual(chapter.get_absolute_url(), "/guides/test-guide/test-chapter/")


class ChapterEverywhereTests(TransactionTestCase):
    """Tests for chapters showing up in homepage, archives, search, feeds, calendar."""

    def _make_chapter(self, **kwargs):
        defaults = {
            "title": "Test Chapter",
            "body": "Chapter body with **bold**",
            "is_draft": False,
        }
        defaults.update(kwargs)
        if "guide" not in defaults:
            defaults["guide"] = GuideFactory(is_draft=False)
        return ChapterFactory(**defaults)

    def test_chapter_on_homepage(self):
        chapter = self._make_chapter()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, chapter.title)
        self.assertContains(response, chapter.guide.title)

    def test_draft_chapter_not_on_homepage(self):
        chapter = self._make_chapter(title="Draft Chapter", is_draft=True)
        response = self.client.get("/")
        self.assertNotContains(response, "Draft Chapter")

    def test_chapter_in_draft_guide_not_on_homepage(self):
        guide = GuideFactory(is_draft=True)
        chapter = self._make_chapter(guide=guide, title="Hidden Chapter")
        response = self.client.get("/")
        self.assertNotContains(response, "Hidden Chapter")

    def test_chapter_on_day_archive(self):
        chapter = self._make_chapter()
        # Calendar widget needs at least one Entry
        EntryFactory(created=chapter.created)
        url = "/{}/".format(chapter.created.strftime("%Y/%b/%-d"))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, chapter.title)
        self.assertContains(response, chapter.guide.title)

    def test_draft_chapter_not_on_day_archive(self):
        chapter = self._make_chapter(title="Draft Day Chapter", is_draft=True)
        # Create a non-draft item on the same day so the page exists
        EntryFactory(created=chapter.created)
        url = "/{}/".format(chapter.created.strftime("%Y/%b/%-d"))
        response = self.client.get(url)
        self.assertNotContains(response, "Draft Day Chapter")

    def test_chapter_on_month_archive(self):
        chapter = self._make_chapter()
        # Calendar widget needs at least one Entry
        EntryFactory(created=chapter.created)
        url = "/{}/".format(chapter.created.strftime("%Y/%b"))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, chapter.title)

    def test_chapter_on_tag_archive(self):
        tag = Tag.objects.create(tag="testchaptertag")
        chapter = self._make_chapter()
        chapter.tags.add(tag)
        response = self.client.get("/tags/testchaptertag/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, chapter.title)
        self.assertContains(response, chapter.guide.title)

    def test_draft_chapter_not_on_tag_archive(self):
        tag = Tag.objects.create(tag="testdrafttag")
        chapter = self._make_chapter(title="Draft Tagged", is_draft=True)
        chapter.tags.add(tag)
        # Also add a published item so the tag page exists
        entry = EntryFactory()
        entry.tags.add(tag)
        response = self.client.get("/tags/testdrafttag/")
        self.assertNotContains(response, "Draft Tagged")

    def test_chapter_in_draft_guide_not_on_tag_archive(self):
        tag = Tag.objects.create(tag="guidedrafttag")
        guide = GuideFactory(is_draft=True)
        chapter = self._make_chapter(guide=guide, title="Guide Draft Tagged")
        chapter.tags.add(tag)
        entry = EntryFactory()
        entry.tags.add(tag)
        response = self.client.get("/tags/guidedrafttag/")
        self.assertNotContains(response, "Guide Draft Tagged")

    def test_chapter_in_search(self):
        chapter = self._make_chapter(
            title="Searchable Chapter", body="unique searchterm here"
        )
        # Update search index
        from django.contrib.postgres.search import SearchVector
        from django.db.models import Value, TextField
        from guides.models import Chapter
        import operator
        from functools import reduce

        components = chapter.index_components()
        search_vectors = []
        for weight, text in components.items():
            search_vectors.append(
                SearchVector(Value(text, output_field=TextField()), weight=weight)
            )
        Chapter.objects.filter(pk=chapter.pk).update(
            search_document=reduce(operator.add, search_vectors)
        )

        response = self.client.get("/search/?q=searchterm")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Searchable Chapter")

    def test_chapter_in_everything_feed(self):
        chapter = self._make_chapter(title="Feed Chapter")
        response = self.client.get("/atom/everything/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Feed Chapter")
        self.assertContains(response, chapter.guide.title)

    def test_draft_chapter_not_in_everything_feed(self):
        self._make_chapter(title="Draft Feed Chapter", is_draft=True)
        response = self.client.get("/atom/everything/")
        self.assertNotContains(response, "Draft Feed Chapter")

    def test_chapter_markdown_copy_fence_in_atom_feed_uses_pre(self):
        """In atom feeds, ```markdown-copy fences should render as <pre> not <markdown-copy><textarea>."""
        body = "```markdown-copy\n# Hello\n\nSome **bold** text\n```"
        self._make_chapter(title="Feed Copy Chapter", body=body)
        response = self.client.get("/atom/everything/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # HTML is XML-escaped inside <summary type="html"> in an atom feed
        self.assertNotIn("markdown-copy", content)
        self.assertNotIn("textarea", content)
        self.assertIn("&lt;pre&gt;", content)
        self.assertIn("&lt;/pre&gt;", content)
        # Content should still be present
        self.assertIn("# Hello", content)
        self.assertIn("Some **bold** text", content)

    def test_chapter_guide_breadcrumb_style(self):
        """Chapter should show guide name with > and no underline."""
        chapter = self._make_chapter()
        response = self.client.get("/")
        content = response.content.decode()
        self.assertIn(chapter.guide.title, content)
        self.assertIn("&gt;", content)
        self.assertIn("border-bottom: none", content)
        self.assertIn("text-decoration: none", content)

    def test_chapter_body_rendered_as_markdown(self):
        chapter = self._make_chapter(body="- item one\n- item two\n- item three")
        response = self.client.get("/")
        content = response.content.decode()
        self.assertIn("<li>", content)
        self.assertIn("item one", content)

    def test_chapter_fenced_code_block_python(self):
        """Fenced code blocks with a language should produce syntax-highlighted HTML."""
        body = '```python\ndef hi():\n    print("Hello")\n```'
        chapter = self._make_chapter(body=body)
        html = str(chapter.body_rendered())
        self.assertIn('<div class="codehilite">', html)
        self.assertIn("<span", html)
        self.assertRegex(html, r'class="[a-z]+[0-9]*"')

    def test_chapter_fenced_code_block_html(self):
        """Fenced HTML code blocks should produce syntax-highlighted HTML with tag spans."""
        body = "```html\n<p>Hi</p>\n```"
        chapter = self._make_chapter(body=body)
        html = str(chapter.body_rendered())
        self.assertIn('<div class="codehilite">', html)
        self.assertIn('<span class="nt">', html)

    def test_chapter_fenced_code_block_in_blockquote(self):
        """Fenced code blocks inside blockquotes should be syntax-highlighted."""
        body = "> Example:\n> ```html\n> <p>Hi</p>\n> ```"
        chapter = self._make_chapter(body=body)
        html = str(chapter.body_rendered())
        self.assertIn("<blockquote>", html)
        self.assertIn('<div class="codehilite">', html)
        self.assertIn('<span class="nt">', html)

    def test_chapter_markdown_copy_fence(self):
        """```markdown-copy fence should produce <markdown-copy><textarea>...</textarea></markdown-copy>."""
        body = "```markdown-copy\n# Hello\n\nSome **bold** text\n```"
        chapter = self._make_chapter(body=body)
        html = str(chapter.body_rendered())
        self.assertIn("<markdown-copy><textarea>", html)
        self.assertIn("</textarea></markdown-copy>", html)
        self.assertNotIn("<p><markdown-copy>", html)
        # Content should be HTML-escaped, not rendered as markdown
        self.assertIn("# Hello", html)
        self.assertIn("Some **bold** text", html)

    def test_chapter_has_tags(self):
        """Chapter (extending BaseModel) should support tags."""
        tag = Tag.objects.create(tag="chaptertest")
        chapter = self._make_chapter()
        chapter.tags.add(tag)
        self.assertEqual(
            list(chapter.tags.values_list("tag", flat=True)), ["chaptertest"]
        )

    def test_chapter_index_components(self):
        """Chapter should return title, body, and tags for search indexing."""
        tag = Tag.objects.create(tag="indextest")
        chapter = self._make_chapter(title="Index Title", body="Index Body")
        chapter.tags.add(tag)
        components = chapter.index_components()
        self.assertEqual(components["A"], "Index Title")
        self.assertEqual(components["C"], "Index Body")
        self.assertIn("indextest", components["B"])

    def test_chapter_word_count_inline_with_last_paragraph(self):
        """When chapter has >3 paragraphs, word count should be inline in the last shown paragraph, not a separate <p>."""
        body = "Para one.\n\nPara two.\n\nPara three.\n\nPara four."
        chapter = self._make_chapter(body=body)
        response = self.client.get("/")
        content = response.content.decode()
        # The word count link should NOT be in its own <p>
        self.assertNotIn("<p><span", content)
        # It should appear inline before </p>
        self.assertIn("words</a>]</span></p>", content)
        # The third paragraph text and the word count should be in the same <p>
        self.assertIn("Para three.", content)
        self.assertIn("word", content)

    def test_chapter_short_body_no_word_count(self):
        """When chapter has <=3 paragraphs, no word count should be shown."""
        body = "Para one.\n\nPara two.\n\nPara three."
        chapter = self._make_chapter(body=body)
        response = self.client.get("/")
        content = response.content.decode()
        self.assertIn("Para one.", content)
        self.assertIn("Para three.", content)
        self.assertNotIn("words</a>]", content)

    def test_chapter_single_paragraph_no_word_count(self):
        """A chapter with a single paragraph should not show word count."""
        chapter = self._make_chapter(body="Just one paragraph.")
        response = self.client.get("/")
        content = response.content.decode()
        self.assertIn("Just one paragraph.", content)
        self.assertNotIn("words</a>]", content)
        self.assertNotIn("word</a>]", content)

    def test_chapter_word_count_on_tag_page(self):
        """Word count should also be inline on tag archive pages."""
        body = "Para one.\n\nPara two.\n\nPara three.\n\nPara four."
        tag = Tag.objects.create(tag="excerpttest")
        chapter = self._make_chapter(body=body)
        chapter.tags.add(tag)
        response = self.client.get("/tags/excerpttest/")
        content = response.content.decode()
        self.assertNotIn("<p><span", content)
        self.assertIn("words</a>]</span></p>", content)


class ChapterChangeTests(TransactionTestCase):
    def test_change_recorded_on_create(self):
        """Creating a new chapter should automatically create a ChapterChange."""
        guide = GuideFactory(slug="cg1")
        chapter = ChapterFactory(guide=guide, title="New", body="Body", slug="new")
        changes = list(ChapterChange.objects.filter(chapter=chapter))
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].title, "New")
        self.assertEqual(changes[0].body, "Body")
        self.assertEqual(changes[0].created, chapter.created)

    def test_change_recorded_on_title_edit(self):
        guide = GuideFactory(slug="cg2")
        chapter = ChapterFactory(guide=guide, title="Original", body="Body", slug="ch")
        chapter.title = "Updated"
        chapter.save()
        changes = list(
            ChapterChange.objects.filter(chapter=chapter).order_by("created")
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[0].title, "Original")
        self.assertEqual(changes[1].title, "Updated")
        self.assertEqual(changes[1].body, "Body")

    def test_change_recorded_on_body_edit(self):
        guide = GuideFactory(slug="cg3")
        chapter = ChapterFactory(guide=guide, title="Title", body="Old body", slug="ch")
        chapter.body = "New body"
        chapter.save()
        changes = list(
            ChapterChange.objects.filter(chapter=chapter).order_by("created")
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[0].body, "Old body")
        self.assertEqual(changes[1].body, "New body")
        self.assertEqual(changes[1].title, "Title")

    def test_change_recorded_on_is_draft_edit(self):
        guide = GuideFactory(slug="cg4")
        chapter = ChapterFactory(
            guide=guide, title="Title", body="Body", slug="ch", is_draft=True
        )
        chapter.is_draft = False
        chapter.save()
        changes = list(
            ChapterChange.objects.filter(chapter=chapter).order_by("created")
        )
        self.assertEqual(len(changes), 2)
        self.assertTrue(changes[0].is_draft)
        self.assertFalse(changes[1].is_draft)

    def test_no_change_on_untracked_field_edit(self):
        """Editing order should not create an additional ChapterChange."""
        guide = GuideFactory(slug="cg5")
        chapter = ChapterFactory(guide=guide, title="Title", body="Body", slug="ch")
        chapter.order = 99
        chapter.save()
        # Only the initial creation change should exist
        self.assertEqual(ChapterChange.objects.filter(chapter=chapter).count(), 1)

    def test_multiple_changes_recorded(self):
        guide = GuideFactory(slug="cg6")
        chapter = ChapterFactory(guide=guide, title="V1", body="Body", slug="ch")
        chapter.title = "V2"
        chapter.save()
        chapter.title = "V3"
        chapter.save()
        changes = list(
            ChapterChange.objects.filter(chapter=chapter).order_by("created")
        )
        self.assertEqual(len(changes), 3)
        self.assertEqual(changes[0].title, "V1")
        self.assertEqual(changes[1].title, "V2")
        self.assertEqual(changes[2].title, "V3")

    def test_change_defaults(self):
        guide = GuideFactory(slug="cg7")
        chapter = ChapterFactory(guide=guide, title="Title", body="Body", slug="ch")
        change = ChapterChange.objects.filter(chapter=chapter).first()
        self.assertFalse(change.is_notable)
        self.assertEqual(change.change_note, "")

    def test_change_str(self):
        guide = GuideFactory(slug="cg8")
        chapter = ChapterFactory(
            guide=guide, title="My Chapter", body="Body", slug="ch"
        )
        chapter.title = "Updated Chapter"
        chapter.save()
        change = (
            ChapterChange.objects.filter(chapter=chapter).order_by("created").last()
        )
        self.assertIn("Updated Chapter", str(change))


class ChapterChangesPageTests(TransactionTestCase):
    def test_changes_page_initial_version(self):
        """Creating a chapter auto-creates a ChapterChange shown as initial version."""
        guide = GuideFactory(slug="pg2")
        chapter = ChapterFactory(guide=guide, title="Ch", body="Body", slug="ch")
        response = self.client.get("/guides/pg2/ch/changes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Initial version")

    def test_changes_page_shows_diff(self):
        guide = GuideFactory(slug="pg3")
        chapter = ChapterFactory(guide=guide, title="Ch", body="Line one", slug="ch")
        chapter.body = "Line two"
        chapter.save()
        response = self.client.get("/guides/pg3/ch/changes/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("diff-add", content)
        self.assertIn("diff-remove", content)

    def test_changes_page_shows_title_diff(self):
        guide = GuideFactory(slug="pg4")
        chapter = ChapterFactory(guide=guide, title="Old Title", body="Body", slug="ch")
        chapter.title = "New Title"
        chapter.save()
        response = self.client.get("/guides/pg4/ch/changes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Title")

    def test_changes_page_shows_draft_status_change(self):
        guide = GuideFactory(slug="pg5")
        chapter = ChapterFactory(
            guide=guide, title="Ch", body="Body", slug="ch", is_draft=True
        )
        chapter.is_draft = False
        chapter.save()
        # Must be staff to view a chapter whose guide is not draft but chapter was draft
        User.objects.create_superuser("admin", "a@b.com", "pw")
        self.client.login(username="admin", password="pw")
        response = self.client.get("/guides/pg5/ch/changes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Draft status changed")

    def test_changes_page_shows_change_note(self):
        guide = GuideFactory(slug="pg6")
        chapter = ChapterFactory(guide=guide, title="Ch", body="Body", slug="ch")
        # Add a change_note to the auto-created initial change
        change = ChapterChange.objects.get(chapter=chapter)
        change.change_note = "Initial import"
        change.save()
        response = self.client.get("/guides/pg6/ch/changes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Initial import")

    def test_changes_page_draft_chapter_404_for_anonymous(self):
        guide = GuideFactory(slug="pg7")
        ChapterFactory(guide=guide, slug="draft-ch", is_draft=True)
        response = self.client.get("/guides/pg7/draft-ch/changes/")
        self.assertEqual(response.status_code, 404)

    def test_changes_page_draft_guide_404_for_anonymous(self):
        guide = GuideFactory(slug="pg8", is_draft=True)
        ChapterFactory(guide=guide, slug="ch")
        response = self.client.get("/guides/pg8/ch/changes/")
        self.assertEqual(response.status_code, 404)

    def test_changes_page_draft_visible_for_staff(self):
        User.objects.create_superuser("admin", "a@b.com", "pw")
        self.client.login(username="admin", password="pw")
        guide = GuideFactory(slug="pg9", is_draft=True)
        chapter = ChapterFactory(guide=guide, title="Secret Ch", slug="ch")
        response = self.client.get("/guides/pg9/ch/changes/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Secret Ch")

    def test_changes_page_breadcrumb(self):
        guide = GuideFactory(slug="pg10", title="My Guide")
        chapter = ChapterFactory(
            guide=guide, title="My Chapter", body="Body", slug="ch"
        )
        response = self.client.get("/guides/pg10/ch/changes/")
        self.assertContains(response, "My Guide")
        self.assertContains(response, "My Chapter")
        self.assertContains(response, "/guides/pg10/")
        self.assertContains(response, "/guides/pg10/ch/")


class GuideSectionTests(TransactionTestCase):
    def test_create_section(self):
        guide = GuideFactory(slug="sec-guide")
        section = GuideSectionFactory(
            guide=guide, title="Basics", slug="basics", order=1
        )
        self.assertEqual(section.guide, guide)
        self.assertEqual(section.title, "Basics")
        self.assertEqual(section.slug, "basics")
        self.assertEqual(section.order, 1)
        self.assertEqual(str(section), "Basics")

    def test_section_unique_together(self):
        guide = GuideFactory(slug="sec-guide2")
        GuideSectionFactory(guide=guide, slug="basics", order=1)
        from django.db import IntegrityError

        with self.assertRaises(IntegrityError):
            GuideSectionFactory(guide=guide, slug="basics", order=2)

    def test_section_ordering(self):
        guide = GuideFactory(slug="sec-guide3")
        GuideSectionFactory(guide=guide, title="Second", slug="second", order=2)
        GuideSectionFactory(guide=guide, title="First", slug="first", order=1)
        sections = list(guide.sections.all())
        self.assertEqual(sections[0].title, "First")
        self.assertEqual(sections[1].title, "Second")

    def test_chapter_section_fk(self):
        guide = GuideFactory(slug="sec-fk")
        section = GuideSectionFactory(guide=guide, slug="basics", order=1)
        chapter = ChapterFactory(
            guide=guide,
            title="Ch In Section",
            slug="ch-in-sec",
            order=0,
            section=section,
        )
        self.assertEqual(chapter.section, section)
        self.assertIn(chapter, list(section.chapters.all()))

    def test_chapter_section_nullable(self):
        guide = GuideFactory(slug="sec-null")
        chapter = ChapterFactory(guide=guide, slug="standalone", order=0)
        self.assertIsNone(chapter.section)

    def test_chapter_section_set_null_on_delete(self):
        guide = GuideFactory(slug="sec-del")
        section = GuideSectionFactory(guide=guide, slug="temp", order=1)
        chapter = ChapterFactory(guide=guide, slug="orphan", order=0, section=section)
        section.delete()
        chapter.refresh_from_db()
        self.assertIsNone(chapter.section)

    def test_build_guide_toc_mixed(self):
        from guides.views import build_guide_toc

        guide = GuideFactory(slug="toc-mixed")
        standalone = ChapterFactory(guide=guide, title="Intro", slug="intro", order=0)
        section = GuideSectionFactory(
            guide=guide, title="Basics", slug="basics", order=1
        )
        ch_in_sec1 = ChapterFactory(
            guide=guide, title="Glossary", slug="glossary", order=0, section=section
        )
        ch_in_sec2 = ChapterFactory(
            guide=guide, title="Install", slug="install", order=1, section=section
        )

        toc = build_guide_toc(guide)
        self.assertEqual(len(toc), 2)
        self.assertEqual(toc[0]["type"], "chapter")
        self.assertEqual(toc[0]["chapter"], standalone)
        self.assertEqual(toc[1]["type"], "section")
        self.assertEqual(toc[1]["section"], section)
        self.assertEqual(toc[1]["chapters"], [ch_in_sec1, ch_in_sec2])

    def test_build_guide_toc_hides_empty_sections(self):
        from guides.views import build_guide_toc

        guide = GuideFactory(slug="toc-empty")
        GuideSectionFactory(guide=guide, title="Empty", slug="empty", order=1)
        ChapterFactory(guide=guide, title="Solo", slug="solo", order=0)

        toc = build_guide_toc(guide)
        self.assertEqual(len(toc), 1)
        self.assertEqual(toc[0]["type"], "chapter")

    def test_build_guide_toc_hides_draft_chapters(self):
        from guides.views import build_guide_toc

        guide = GuideFactory(slug="toc-drafts")
        section = GuideSectionFactory(guide=guide, slug="sec", order=1)
        ChapterFactory(
            guide=guide, slug="draft-ch", order=0, section=section, is_draft=True
        )
        # Section has only draft chapters, so should be hidden
        toc = build_guide_toc(guide)
        self.assertEqual(len(toc), 0)

    def test_flatten_toc(self):
        from guides.views import build_guide_toc, flatten_toc

        guide = GuideFactory(slug="toc-flat")
        ch1 = ChapterFactory(guide=guide, title="Intro", slug="intro", order=0)
        section = GuideSectionFactory(guide=guide, slug="basics", order=1)
        ch2 = ChapterFactory(guide=guide, slug="glossary", order=0, section=section)
        ch3 = ChapterFactory(guide=guide, slug="install", order=1, section=section)

        toc = build_guide_toc(guide)
        flat = flatten_toc(toc)
        self.assertEqual(flat, [ch1, ch2, ch3])

    def test_guide_detail_shows_section_headings(self):
        guide = GuideFactory(slug="view-sec")
        ChapterFactory(guide=guide, title="Intro Ch", slug="intro", order=0)
        section = GuideSectionFactory(
            guide=guide, title="Basics Section", slug="basics", order=1
        )
        ChapterFactory(
            guide=guide,
            title="Ch In Basics",
            slug="ch-basics",
            order=0,
            section=section,
        )
        response = self.client.get("/guides/view-sec/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Intro Ch")
        self.assertContains(response, "Basics Section")
        self.assertContains(response, "Ch In Basics")
        # Section title should be bold/strong, not a link
        self.assertContains(response, "<strong>Basics Section</strong>")

    def test_guide_detail_hides_empty_section(self):
        guide = GuideFactory(slug="view-empty-sec")
        ChapterFactory(guide=guide, title="Solo Ch", slug="solo", order=0)
        GuideSectionFactory(guide=guide, title="Ghost Section", slug="ghost", order=1)
        response = self.client.get("/guides/view-empty-sec/")
        self.assertContains(response, "Solo Ch")
        self.assertNotContains(response, "Ghost Section")

    def test_chapter_sidebar_shows_section_headings(self):
        guide = GuideFactory(slug="sidebar-sec")
        section = GuideSectionFactory(
            guide=guide, title="My Section", slug="my-sec", order=1
        )
        ch1 = ChapterFactory(
            guide=guide, title="Standalone Ch", slug="standalone", order=0
        )
        ch2 = ChapterFactory(
            guide=guide, title="Sec Ch", slug="sec-ch", order=0, section=section
        )
        response = self.client.get("/guides/sidebar-sec/standalone/")
        self.assertEqual(response.status_code, 200)
        # Sidebar should show the section heading
        self.assertContains(response, "<strong>My Section</strong>")
        self.assertContains(response, "Standalone Ch")
        self.assertContains(response, "Sec Ch")

    def test_chapter_prev_next_ignores_sections(self):
        guide = GuideFactory(slug="nav-sec")
        section = GuideSectionFactory(guide=guide, slug="sec", order=1)
        ch1 = ChapterFactory(guide=guide, title="First", slug="first", order=0)
        ch2 = ChapterFactory(
            guide=guide, title="Second", slug="second", order=0, section=section
        )
        ch3 = ChapterFactory(
            guide=guide, title="Third", slug="third", order=1, section=section
        )
        # First chapter: next should be Second (in section), flat walk
        response = self.client.get("/guides/nav-sec/first/")
        self.assertContains(response, "Second")
        # Second chapter: prev=First, next=Third
        response = self.client.get("/guides/nav-sec/second/")
        self.assertContains(response, "First")
        self.assertContains(response, "Third")
        # Third chapter: prev=Second, no next
        response = self.client.get("/guides/nav-sec/third/")
        self.assertContains(response, "Second")


class UnlistedChapterTests(TransactionTestCase):
    """Tests for is_unlisted chapter behavior.

    Unlisted chapters should be omitted from homepage, feeds, and archive pages
    but should still appear in /search/ results and on guide pages themselves.
    """

    def _make_chapter(self, **kwargs):
        defaults = {
            "title": "Test Chapter",
            "body": "Chapter body content",
            "is_draft": False,
        }
        defaults.update(kwargs)
        if "guide" not in defaults:
            defaults["guide"] = GuideFactory(is_draft=False)
        return ChapterFactory(**defaults)

    def _make_unlisted_chapter(self, **kwargs):
        kwargs.setdefault("is_unlisted", True)
        return self._make_chapter(**kwargs)

    # --- Should be EXCLUDED from these pages ---

    def test_unlisted_chapter_not_on_homepage(self):
        self._make_unlisted_chapter(title="Unlisted Appendix")
        response = self.client.get("/")
        self.assertNotContains(response, "Unlisted Appendix")

    def test_listed_chapter_still_on_homepage(self):
        """Sanity check: a normal (listed) chapter still appears on homepage."""
        self._make_chapter(title="Listed Chapter")
        response = self.client.get("/")
        self.assertContains(response, "Listed Chapter")

    def test_unlisted_chapter_not_in_everything_feed(self):
        self._make_unlisted_chapter(title="Unlisted Feed Chapter")
        response = self.client.get("/atom/everything/")
        self.assertNotContains(response, "Unlisted Feed Chapter")

    def test_unlisted_chapter_not_on_day_archive(self):
        chapter = self._make_unlisted_chapter(title="Unlisted Day Chapter")
        # Need a non-unlisted item so the day page exists
        EntryFactory(created=chapter.created)
        url = "/{}/".format(chapter.created.strftime("%Y/%b/%-d"))
        response = self.client.get(url)
        self.assertNotContains(response, "Unlisted Day Chapter")

    def test_unlisted_chapter_not_on_month_archive(self):
        chapter = self._make_unlisted_chapter(title="Unlisted Month Chapter")
        EntryFactory(created=chapter.created)
        url = "/{}/".format(chapter.created.strftime("%Y/%b"))
        response = self.client.get(url)
        self.assertNotContains(response, "Unlisted Month Chapter")

    def test_unlisted_chapter_not_on_year_archive_count(self):
        chapter = self._make_unlisted_chapter(title="Unlisted Year Chapter")
        response = self.client.get("/{}/".format(chapter.created.year))
        # The year archive shows counts; unlisted chapter should not be counted
        self.assertNotContains(response, "chapter")

    def test_unlisted_chapter_not_on_tag_archive(self):
        tag = Tag.objects.create(tag="unlistedtagtest")
        chapter = self._make_unlisted_chapter(title="Unlisted Tagged")
        chapter.tags.add(tag)
        # Need another item so the tag page exists
        entry = EntryFactory()
        entry.tags.add(tag)
        response = self.client.get("/tags/unlistedtagtest/")
        self.assertNotContains(response, "Unlisted Tagged")

    # --- Should STILL appear on these pages ---

    def test_unlisted_chapter_in_search(self):
        chapter = self._make_unlisted_chapter(
            title="Unlisted Searchable", body="unique_unlisted_term here"
        )
        # Update search index
        from django.contrib.postgres.search import SearchVector
        from django.db.models import Value, TextField
        from guides.models import Chapter
        import operator
        from functools import reduce

        components = chapter.index_components()
        search_vectors = []
        for weight, text in components.items():
            search_vectors.append(
                SearchVector(Value(text, output_field=TextField()), weight=weight)
            )
        Chapter.objects.filter(pk=chapter.pk).update(
            search_document=reduce(operator.add, search_vectors)
        )

        response = self.client.get("/search/?q=unique_unlisted_term")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unlisted Searchable")

    def test_unlisted_chapter_on_guide_index(self):
        guide = GuideFactory(is_draft=False, title="Guide With Unlisted")
        self._make_chapter(guide=guide, title="Normal Ch", order=1)
        self._make_unlisted_chapter(guide=guide, title="Unlisted Ch", order=2)
        response = self.client.get("/guides/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Guide With Unlisted")
        # Both chapters should be counted/visible on the guide index
        self.assertContains(response, "2 chapters")

    def test_unlisted_chapter_on_guide_detail(self):
        guide = GuideFactory(slug="unlisted-guide", is_draft=False)
        self._make_chapter(
            guide=guide, title="Normal Detail Ch", slug="normal", order=1
        )
        self._make_unlisted_chapter(
            guide=guide, title="Unlisted Detail Ch", slug="unlisted", order=2
        )
        response = self.client.get("/guides/unlisted-guide/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Normal Detail Ch")
        self.assertContains(response, "Unlisted Detail Ch")

    def test_unlisted_chapter_accessible_directly(self):
        guide = GuideFactory(slug="direct-guide", is_draft=False)
        self._make_unlisted_chapter(
            guide=guide,
            title="Unlisted Direct Ch",
            slug="unlisted-ch",
            body="Direct body",
        )
        response = self.client.get("/guides/direct-guide/unlisted-ch/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unlisted Direct Ch")

    def test_unlisted_chapter_defaults_to_false(self):
        chapter = self._make_chapter()
        self.assertFalse(chapter.is_unlisted)


class FirstThreeParagraphsTests(TransactionTestCase):
    def test_three_or_fewer_paragraphs_returned_unchanged(self):
        html = "<p>One</p><p>Two</p><p>Three</p>"
        result = str(first_three_paragraphs(html))
        self.assertEqual(result, html)

    def test_more_than_three_paragraphs_truncated(self):
        html = "<p>One</p><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<p>One</p>", result)
        self.assertIn("<p>Two</p>", result)
        self.assertIn("<p>Three</p>", result)
        self.assertNotIn("<p>Four</p>", result)

    def test_headings_included_in_summary(self):
        html = "<p>One</p><h2>A heading</h2><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("A heading", result)
        self.assertIn("<p>One</p>", result)
        self.assertIn("<p>Two</p>", result)
        self.assertIn("<p>Three</p>", result)
        self.assertNotIn("<p>Four</p>", result)

    def test_heading_level_adjusted_by_two(self):
        html = "<p>One</p><h2>Heading</h2><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<h4>Heading</h4>", result)
        self.assertNotIn("<h2>", result)

    def test_h3_becomes_h5(self):
        html = "<p>One</p><h3>Sub heading</h3><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<h5>Sub heading</h5>", result)
        self.assertNotIn("<h3>", result)

    def test_h5_and_h6_cap_at_h6(self):
        html = "<p>One</p><h5>Deep</h5><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<h6>Deep</h6>", result)

    def test_heading_id_stripped(self):
        html = '<p>One</p><h2 id="my-heading">Heading</h2><p>Two</p><p>Three</p><p>Four</p>'
        result = str(first_three_paragraphs(html))
        self.assertNotIn("id=", result)
        self.assertIn("<h4>Heading</h4>", result)

    def test_heading_after_third_paragraph_excluded(self):
        html = "<p>One</p><p>Two</p><p>Three</p><h2>Late heading</h2><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertNotIn("Late heading", result)

    def test_heading_before_any_paragraph(self):
        html = "<h2>First heading</h2><p>One</p><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<h4>First heading</h4>", result)
        self.assertIn("<p>One</p>", result)

    def test_multiple_headings_between_paragraphs(self):
        html = "<p>One</p><h2>H2</h2><h3>H3</h3><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertIn("<h4>H2</h4>", result)
        self.assertIn("<h5>H3</h5>", result)

    def test_no_headings_still_works(self):
        html = "<p>One</p><p>Two</p><p>Three</p><p>Four</p>"
        result = str(first_three_paragraphs(html))
        self.assertNotIn("<p>Four</p>", result)
        self.assertEqual(result.count("<p>"), 3)


class CloudflarePurgeTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@b.com", "password")

    def test_admin_purge_requires_login(self):
        response = self.client.post("/admin/purge-cache/")
        assert response.status_code == 302
        assert "/admin/login/" in response["Location"]

    def test_admin_purge_requires_post(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/purge-cache/")
        assert response.status_code == 405

    def test_admin_purge_calls_sdk_and_flashes_success(self):
        from unittest.mock import patch
        from cloudflare import Omit

        self.client.login(username="admin", password="password")
        with (
            patch("blog.views.Cloudflare") as mock_cf,
            patch.dict("blog.views.os.environ", {"CLOUDFLARE_EMAIL": "a@b.com"}),
            self.settings(CLOUDFLARE_API_TOKEN="t0ken", CLOUDFLARE_ZONE_ID="zone123"),
        ):
            response = self.client.post("/admin/purge-cache/", follow=False)
            mock_cf.assert_called_once()
            _, kwargs = mock_cf.call_args
            self.assertEqual(kwargs["api_token"], "t0ken")
            self.assertEqual(kwargs["default_headers"]["Authorization"], "Bearer t0ken")
            self.assertIsInstance(kwargs["default_headers"]["X-Auth-Email"], Omit)
            mock_cf.return_value.cache.purge.assert_called_once_with(
                zone_id="zone123", purge_everything=True
            )
        assert response.status_code == 301
        assert response["Location"] == "/admin/"
        # Follow the redirect and check the flash message rendered
        response = self.client.get("/admin/")
        self.assertContains(response, "Cloudflare cache purged")

    def test_admin_purge_flashes_error_on_sdk_failure(self):
        from unittest.mock import patch
        from cloudflare import CloudflareError

        self.client.login(username="admin", password="password")
        with patch("blog.views.Cloudflare") as mock_cf:
            mock_cf.return_value.cache.purge.side_effect = CloudflareError("boom")
            self.client.post("/admin/purge-cache/")
            response = self.client.get("/admin/")
        self.assertContains(response, "Cloudflare cache purge failed: boom")

    def test_admin_index_renders_purge_button(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/")
        self.assertContains(response, "Purge Cloudflare cache")
        self.assertContains(response, "/admin/purge-cache/")


class LiveUpdateTests(TransactionTestCase):
    def test_entry_without_live_updates(self):
        entry = EntryFactory()
        response = self.client.get(entry.get_absolute_url())
        self.assertNotContains(response, 'id="live-updates"')
        self.assertNotContains(response, "/static/live-updates.")

    def test_entry_with_live_updates_not_polling(self):
        entry = EntryFactory()
        update = LiveUpdate.objects.create(entry=entry, content="<em>Hello</em>")
        response = self.client.get(entry.get_absolute_url())
        self.assertContains(
            response, '<div id="live-updates" data-entry-id="{}">'.format(entry.pk)
        )
        self.assertContains(response, 'data-update-id="{}"'.format(update.pk))
        self.assertContains(response, "<em>Hello</em>")
        self.assertContains(response, "/static/live-updates.")
        self.assertNotContains(response, "data-poll")

    def test_entry_polling_without_updates_yet(self):
        entry = EntryFactory(poll_live_updates=True)
        response = self.client.get(entry.get_absolute_url())
        self.assertContains(
            response,
            '<div id="live-updates" data-entry-id="{}" data-poll="1">'.format(entry.pk),
        )
        self.assertContains(response, "/static/live-updates.")

    def test_updates_json(self):
        entry = EntryFactory()
        update1 = LiveUpdate.objects.create(entry=entry, content="One")
        update2 = LiveUpdate.objects.create(entry=entry, content="Two")
        data = self.client.get("/updates/{}.json".format(entry.pk)).json()
        self.assertIs(data["poll"], False)
        self.assertEqual([u["id"] for u in data["updates"]], [update1.pk, update2.pk])
        data = self.client.get(
            "/updates/{}.json?since={}".format(entry.pk, update1.pk)
        ).json()
        self.assertEqual([u["content"] for u in data["updates"]], ["Two"])
        entry.poll_live_updates = True
        entry.save()
        data = self.client.get("/updates/{}.json".format(entry.pk)).json()
        self.assertIs(data["poll"], True)

    def test_migration_removes_pasted_live_updates_js(self):
        from django.apps import apps
        import importlib

        migration = importlib.import_module(
            "blog.migrations.0053_remove_pasted_live_updates_js"
        )
        pasted = (
            "<script>\r\n"
            'document.addEventListener("DOMContentLoaded", () => {\r\n'
            "const entryId = 1;\r\n"
            "function pollUpdates() {}\r\n"
            "function addSortToggleLink() {}\r\n"
            "// pollUpdates();\r\n"
            "addSortToggleLink();\r\n"
            "});\r\n"
            "</script>"
        )
        other_script = "<script>console.log('pollUpdates');</script>"
        pasted_plus_more = pasted + '\n<script src="/other.js"></script>'
        live = EntryFactory(extra_head_html=pasted)
        untouched = [
            EntryFactory(extra_head_html=other_script),
            EntryFactory(extra_head_html=pasted_plus_more),
            EntryFactory(extra_head_html=None),
        ]
        migration.remove_pasted_live_updates_js(apps, None)
        live.refresh_from_db()
        self.assertEqual(live.extra_head_html, "")
        for entry, expected in zip(untouched, [other_script, pasted_plus_more, None]):
            entry.refresh_from_db()
            self.assertEqual(entry.extra_head_html, expected)


class LivePhotoTests(TransactionTestCase):
    IMAGE_URL = "https://static.simonwillison.net/static/2026/live-20260929-143212.avif"

    def setUp(self):
        from blog.models import LiveUpdate

        self.superuser = User.objects.create_superuser(
            username="admin", password="password", email="admin@example.com"
        )
        now = timezone.now()
        self.old_live = EntryFactory(
            title="Old live blog", created=now - timedelta(days=30)
        )
        self.current_live = EntryFactory(
            title="Current live blog", created=now - timedelta(days=20)
        )
        self.newest = EntryFactory(
            title="Newest entry", created=now - timedelta(days=1)
        )
        for entry, age in ((self.old_live, 25), (self.current_live, 2)):
            update = LiveUpdate.objects.create(entry=entry, content="Hello")
            LiveUpdate.objects.filter(pk=update.pk).update(
                created=now - timedelta(days=age)
            )

    def create(self, **overrides):
        data = {
            "entry_id": self.current_live.pk,
            "image_url": self.IMAGE_URL,
            "alt": 'A "slide" <with> text',
            "caption": "The *keynote* by [Simon](https://simonwillison.net/)",
            "width": 1280,
            "height": 960,
        }
        data.update(overrides)
        return self.client.post(
            "/admin/live-photo/create/",
            json.dumps(data),
            content_type="application/json",
        )

    def test_page_requires_login(self):
        response = self.client.get("/admin/live-photo/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])

    def test_page_requires_superuser(self):
        User.objects.create_user(username="staff", password="password", is_staff=True)
        self.client.login(username="staff", password="password")
        self.assertEqual(self.client.get("/admin/live-photo/").status_code, 403)

    def test_page_defaults_to_most_recently_updated_entry(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/live-photo/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_entry"], self.current_live)
        self.assertEqual(
            [e.pk for e in response.context["entries"]],
            [self.current_live.pk, self.old_live.pk, self.newest.pk],
        )
        self.assertContains(
            response,
            '<option value="{}" data-url="{}" selected>'.format(
                self.current_live.pk, self.current_live.get_absolute_url()
            ),
        )

    def test_page_defaults_to_entry_with_polling_turned_on(self):
        # A live blog that has just started has no updates yet
        self.newest.poll_live_updates = True
        self.newest.save()
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/live-photo/")
        self.assertEqual(response.context["selected_entry"], self.newest)
        self.assertEqual(
            [e.pk for e in response.context["entries"]],
            [self.newest.pk, self.current_live.pk, self.old_live.pk],
        )
        self.assertContains(response, "{} (live)".format(self.newest.title))
        self.assertNotContains(response, "{} (live)".format(self.current_live.title))

    def test_page_entry_query_string(self):
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/live-photo/?entry={}".format(self.newest.pk))
        self.assertEqual(response.context["selected_entry"], self.newest)
        # Entries outside the recent list are added to the top
        older = EntryFactory(created=timezone.now() - timedelta(days=400))
        for _ in range(10):
            EntryFactory()
        response = self.client.get("/admin/live-photo/?entry={}".format(older.pk))
        self.assertEqual(response.context["selected_entry"], older)
        self.assertEqual(response.context["entries"][0], older)
        # Unknown IDs fall back to the default
        response = self.client.get("/admin/live-photo/?entry=999999")
        self.assertEqual(response.context["selected_entry"], self.current_live)

    def test_page_with_no_entries(self):
        from blog.models import Entry

        Entry.objects.all().delete()
        self.client.login(username="admin", password="password")
        response = self.client.get("/admin/live-photo/")
        self.assertContains(response, "There are no entries to post to yet.")

    def test_create_live_update(self):
        self.client.login(username="admin", password="password")
        response = self.create()
        self.assertEqual(response.status_code, 200)
        update = self.current_live.updates.order_by("-id").first()
        self.assertEqual(
            update.content,
            'The <em>keynote</em> by <a href="https://simonwillison.net/">Simon</a><br>'
            '<img src="{}" alt="A &quot;slide&quot; &lt;with&gt; text" '
            'width="1280" height="960" style="max-width: 100%; height: auto;">'.format(
                self.IMAGE_URL
            ),
        )
        data = response.json()
        self.assertEqual(data["id"], update.pk)
        self.assertEqual(
            data["url"],
            "{}#live-update-{}".format(self.current_live.get_absolute_url(), update.pk),
        )

    def test_create_with_multi_paragraph_caption(self):
        self.client.login(username="admin", password="password")
        response = self.create(caption="First\n\nSecond")
        # The outer <p> tags are stripped, entry_updates.html provides them
        self.assertTrue(
            response.json()["content"].startswith("First</p>\n<p>Second<br><img ")
        )

    def test_create_without_caption(self):
        self.client.login(username="admin", password="password")
        response = self.create(caption="  ")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["content"].startswith('<br><img src="'))

    def test_create_is_idempotent_for_same_image(self):
        self.client.login(username="admin", password="password")
        first = self.create().json()
        second = self.create().json()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.current_live.updates.count(), 2)

    def test_create_validation(self):
        self.client.login(username="admin", password="password")
        for overrides, status, error in (
            ({"entry_id": 999999}, 404, "Entry not found"),
            ({"entry_id": "nope"}, 404, "Entry not found"),
            (
                {"image_url": "https://example.com/evil.avif"},
                400,
                "image_url must start with https://static.simonwillison.net/",
            ),
            ({"alt": "   "}, 400, "Alt text is required"),
            ({"width": "wide"}, 400, "width and height must be integers"),
            ({"height": 0}, 400, "width and height are out of range"),
        ):
            with self.subTest(overrides=overrides):
                response = self.create(**overrides)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"error": error})
        response = self.client.post(
            "/admin/live-photo/create/", "not json", content_type="application/json"
        )
        self.assertEqual(response.json(), {"error": "Request body must be JSON"})
        self.assertEqual(self.current_live.updates.count(), 1)

    def test_create_requires_superuser(self):
        User.objects.create_user(username="staff", password="password", is_staff=True)
        self.client.login(username="staff", password="password")
        self.assertEqual(self.create().status_code, 403)
        self.client.logout()
        self.assertEqual(self.create().status_code, 302)
        self.assertEqual(self.current_live.updates.count(), 1)

    def test_create_requires_csrf_token(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.login(username="admin", password="password")
        response = client.post(
            "/admin/live-photo/create/", "{}", content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_index_links_to_live_photo(self):
        self.client.login(username="admin", password="password")
        self.assertContains(self.client.get("/admin/"), 'href="/admin/live-photo/"')


class SeriesMixedContentTests(TransactionTestCase):
    def setUp(self):
        from blog.models import Series

        self.series = Series.objects.create(
            slug="mixed", title="Mixed series", summary="A series of things"
        )
        base = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        self.entry = EntryFactory(
            series=self.series, title="The entry", created=base, body="<p>Hi</p>"
        )
        self.blogmark = BlogmarkFactory(
            series=self.series,
            link_title="The link",
            created=base + timedelta(days=1),
        )
        self.quotation = QuotationFactory(
            series=self.series,
            source="Somebody",
            quotation="A quote",
            created=base + timedelta(days=2),
        )
        self.note = NoteFactory(
            series=self.series, body="A note", created=base + timedelta(days=3)
        )
        self.draft_note = NoteFactory(
            series=self.series,
            body="Draft note",
            title="Secret draft",
            is_draft=True,
            created=base + timedelta(days=4),
        )

    def test_items_oldest_first(self):
        self.assertEqual(
            self.series.items_oldest_first(),
            [self.entry, self.blogmark, self.quotation, self.note],
        )

    def test_series_titles(self):
        self.assertEqual(self.entry.series_title(), "The entry")
        self.assertEqual(self.blogmark.series_title(), "The link")
        self.assertEqual(self.quotation.series_title(), "Quoting Somebody")
        self.assertEqual(self.note.series_title(), "Note on 4th January 2026")

    def test_series_page_shows_all_types(self):
        response = self.client.get("/series/mixed/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["obj"] for item in response.context["items"]],
            [self.entry, self.blogmark, self.quotation, self.note],
        )
        self.assertEqual(
            [item["type"] for item in response.context["items"]],
            ["entry", "blogmark", "quotation", "note"],
        )
        self.assertNotContains(response, "Draft note")

    def test_series_index_lists_all_types(self):
        response = self.client.get("/series/")
        for text in ("The entry", "The link", "Quoting Somebody", "Note on 4th"):
            self.assertContains(response, text)
        self.assertNotContains(response, "Secret draft")

    def test_series_feed_includes_all_types(self):
        response = self.client.get("/series/mixed.atom")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        titles = [e.find("atom:title", ns).text for e in root.findall("atom:entry", ns)]
        self.assertEqual(
            titles,
            ["Note on 4th January 2026", "Quoting Somebody", "The link", "The entry"],
        )

    def test_sidebar_on_each_item_type(self):
        for obj in (self.entry, self.blogmark, self.quotation, self.note):
            with self.subTest(obj=obj.series_type):
                response = self.client.get(obj.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'class="series-info"')
                self.assertContains(
                    response,
                    '<a href="/series/mixed/">Mixed series</a>',
                    html=True,
                )
                self.assertContains(
                    response,
                    "<li><strong>{}</strong> - ".format(obj.series_title()),
                )
                for other in (self.entry, self.blogmark, self.quotation, self.note):
                    if other is not obj:
                        self.assertContains(
                            response,
                            '<a href="{}">{}</a>'.format(
                                other.get_absolute_url(), other.series_title()
                            ),
                        )
                self.assertNotContains(response, "Secret draft")

    def test_current_item_not_confused_with_same_pk_other_type(self):
        info = self.note.series_info()
        current = [i["obj"] for i in info["items"] if i["is_current"]]
        self.assertEqual(current, [self.note])

    def test_sidebar_windowing_with_mixed_types(self):
        base = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
        extras = [
            NoteFactory(
                series=self.series, body="n%d" % i, created=base + timedelta(days=i)
            )
            for i in range(6)
        ]
        # 10 published items now; the last one shows the 3 before it
        info = extras[-1].series_info()
        self.assertEqual(info["start"], 7)
        self.assertEqual(len(info["items"]), 4)
        self.assertFalse(info["has_next"])
        self.assertTrue(info["items"][-1]["is_current"])
        # The quotation (item 3) shows the first 7 with a "more" link
        info = self.quotation.series_info()
        self.assertEqual(info["start"], 1)
        self.assertTrue(info["has_next"])
