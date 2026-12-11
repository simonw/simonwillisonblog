from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum, Subquery, OuterRef, IntegerField
from django.utils.dateformat import format as date_format
from django.utils.dates import MONTHS_3
from django.db.models.functions import Coalesce
from django.utils.safestring import mark_safe
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey
from django.db.models import JSONField, Count
from django.contrib.postgres.search import SearchVectorField
from django.contrib.postgres.indexes import GinIndex
from django.utils.html import escape, strip_tags
from collections import Counter
import re
import arrow
import datetime
from urllib.parse import quote, urlparse

from django.utils import timezone
from markdown import markdown
from xml.etree import ElementTree

tag_re = re.compile("^[a-z0-9]+$")


class TagQuerySet(models.QuerySet):
    def search(self, term, lookup="icontains"):
        """Match current and previous names without duplicating tags."""
        previous_names = PreviousTagName.objects.filter(
            **{f"previous_name__{lookup}": term}
        )
        return self.filter(
            models.Q(**{f"tag__{lookup}": term})
            | models.Q(pk__in=previous_names.values("tag_id"))
        )


class Tag(models.Model):
    tag = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    objects = TagQuerySet.as_manager()

    def __str__(self):
        return self.tag

    def description_rendered(self):
        if self.description:
            return mark_safe(markdown(self.description))
        else:
            return ""

    def get_absolute_url(self):
        return "/tags/%s/" % self.tag

    def get_link(self, reltag=False):
        return mark_safe(
            '<a href="%s"%s>%s</a>'
            % (self.get_absolute_url(), (reltag and ' rel="tag"' or ""), self)
        )

    def get_reltag(self):
        return self.get_link(reltag=True)

    def entry_count(self):
        return self.entry_set.filter(is_draft=False).count()

    def link_count(self):
        return self.blogmark_set.filter(is_draft=False).count()

    def quote_count(self):
        return self.quotation_set.filter(is_draft=False).count()

    def note_count(self):
        return self.note_set.filter(is_draft=False).count()

    def beat_count(self):
        return self.beat_set.filter(is_draft=False).count()

    def chapter_count(self):
        from guides.models import Chapter

        return Chapter.objects.filter(
            tags=self, is_draft=False, guide__is_draft=False, is_unlisted=False
        ).count()

    def total_count(self):
        entry_count = Subquery(
            Entry.objects.filter(is_draft=False, tags=OuterRef("pk"))
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        blogmark_count = Subquery(
            Blogmark.objects.filter(is_draft=False, tags=OuterRef("pk"))
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        quotation_count = Subquery(
            Quotation.objects.filter(is_draft=False, tags=OuterRef("pk"))
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        note_count = Subquery(
            Note.objects.filter(is_draft=False, tags=OuterRef("pk"))
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        beat_count = Subquery(
            Beat.objects.filter(is_draft=False, tags=OuterRef("pk"))
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        from guides.models import Chapter as GuidesChapter

        chapter_count = Subquery(
            GuidesChapter.objects.filter(
                is_draft=False,
                guide__is_draft=False,
                is_unlisted=False,
                tags=OuterRef("pk"),
            )
            .values("tags")
            .annotate(count=Count("id"))
            .values("count"),
            output_field=IntegerField(),
        )

        result = (
            Tag.objects.filter(pk=self.pk)
            .annotate(
                total_count=Sum(
                    Coalesce(entry_count, 0)
                    + Coalesce(blogmark_count, 0)
                    + Coalesce(quotation_count, 0)
                    + Coalesce(note_count, 0)
                    + Coalesce(beat_count, 0)
                    + Coalesce(chapter_count, 0)
                )
            )
            .values("total_count")
            .first()
        )

        return result["total_count"] if result else 0

    def all_types_queryset(self):
        entries = (
            self.entry_set.all()
            .annotate(type=models.Value("entry", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        blogmarks = (
            self.blogmark_set.all()
            .annotate(type=models.Value("blogmark", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        quotations = (
            self.quotation_set.all()
            .annotate(type=models.Value("quotation", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        notes = (
            self.note_set.all()
            .annotate(type=models.Value("note", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        beats = (
            self.beat_set.all()
            .annotate(type=models.Value("beat", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        chapters = (
            self.guides_chapter_set.all()
            .annotate(type=models.Value("chapter", output_field=models.CharField()))
            .values("pk", "created", "type")
        )
        return entries.union(blogmarks, quotations, notes, beats, chapters).order_by(
            "-created"
        )

    def get_related_tags(self, limit=10):
        """Get all items tagged with this, look at /their/ tags, order by count"""
        from guides.models import Chapter as GuidesChapter

        if not hasattr(self, "_related_tags"):
            counts = Counter()
            for klass, collection in (
                (Entry, "entry_set"),
                (Blogmark, "blogmark_set"),
                (Quotation, "quotation_set"),
                (Note, "note_set"),
                (Beat, "beat_set"),
                (GuidesChapter, "guides_chapter_set"),
            ):
                qs = klass.objects.filter(
                    pk__in=getattr(self, collection).all()
                ).values_list("tags__tag", flat=True)
                counts.update(t for t in qs if t != self.tag)
            tag_names = [p[0] for p in counts.most_common(limit)]
            tags_by_name = {t.tag: t for t in Tag.objects.filter(tag__in=tag_names)}
            # Need a list in the correct order
            self._related_tags = [tags_by_name[name] for name in tag_names]
        return self._related_tags

    def rename_tag(self, new_name):
        PreviousTagName.objects.create(tag=self, previous_name=self.tag)
        self.tag = new_name
        self.save()


class PreviousTagName(models.Model):
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE)
    previous_name = models.SlugField()

    def __str__(self):
        return self.previous_name


class TagMerge(models.Model):
    """Records the details of a tag merge operation."""

    created = models.DateTimeField(auto_now_add=True)
    source_tag_name = models.SlugField(
        help_text="The tag that was merged (and deleted)"
    )
    destination_tag = models.ForeignKey(
        Tag,
        on_delete=models.SET_NULL,
        null=True,
        help_text="The tag that items were merged into",
    )
    destination_tag_name = models.SlugField(
        help_text="Name of destination tag at time of merge"
    )
    details = JSONField(
        default=dict,
        help_text="JSON with affected primary keys for each content type",
    )

    def __str__(self):
        return f"{self.source_tag_name} → {self.destination_tag_name} ({self.created.strftime('%Y-%m-%d %H:%M')})"

    class Meta:
        verbose_name = "Tag Merge"
        verbose_name_plural = "Tag Merges"
        ordering = ("-created",)


class Series(models.Model):
    created = models.DateTimeField(default=timezone.now)
    slug = models.SlugField(max_length=64, unique=True)
    title = models.CharField(max_length=255)
    summary = models.TextField()

    def summary_rendered(self):
        if self.summary:
            return mark_safe(markdown(self.summary))
        else:
            return ""

    def items_oldest_first(self, defer_entry_body=False, prefetch_tags=False):
        "Published entries, blogmarks, quotations and notes in this series"
        entries = self.entry_set.all()
        if defer_entry_body:
            entries = entries.defer("body")
        items = []
        for queryset in (entries, self.blogmark_set, self.quotation_set, self.note_set):
            queryset = queryset.filter(is_draft=False)
            if prefetch_tags:
                queryset = queryset.prefetch_related("tags")
            items.extend(queryset)
        items.sort(key=lambda item: (item.created, item.series_type, item.pk))
        return items

    def get_absolute_url(self):
        return "/series/{}/".format(self.slug)

    def __str__(self):
        return self.title

    class Meta:
        verbose_name_plural = "Series"


class SponsorMessage(models.Model):
    COLOR_SCHEME_CHOICES = [
        ("warm", "Warm"),
        ("lavender", "Lavender"),
        ("sage", "Sage"),
        ("slate", "Slate"),
        ("gold", "Gold"),
        ("rose", "Rose"),
        ("ocean", "Ocean"),
        ("copper", "Copper"),
        ("plum", "Plum"),
        ("mint", "Mint"),
        ("sky", "Sky"),
        ("moss", "Moss"),
    ]

    name = models.CharField(max_length=255)
    message = models.TextField(
        help_text="Rendered as Markdown, so it can include inline links."
    )
    learn_more_url = models.URLField(
        blank=True,
        default="",
        help_text="Optional. Links the sponsor name, or the label if one is set.",
    )
    learn_more_label = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Optional. Shown as a link after the message. Requires a URL.",
    )
    display_from = models.DateTimeField()
    display_until = models.DateTimeField()
    is_active = models.BooleanField(default=False)
    notes = models.TextField(blank=True, default="")
    color_scheme = models.TextField(choices=COLOR_SCHEME_CHOICES)

    def __str__(self):
        return self.name

    def clean(self):
        if self.learn_more_label and not self.learn_more_url:
            raise ValidationError(
                {"learn_more_url": "A learn more label needs a learn more URL."}
            )

    class Meta:
        ordering = ["-pk"]


class Newsletter(models.Model):
    class Kind(models.TextChoices):
        SUBSTACK = "substack", "Substack"
        SPONSOR = "sponsor", "Monthly sponsors"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    title = models.CharField(max_length=255)
    subtitle = models.TextField(
        blank=True, help_text="Plain-text newsletter subheading."
    )
    slug = models.SlugField(max_length=255, unique=True)
    created = models.DateTimeField(
        default=timezone.now,
        help_text="Original send date, not the public release date.",
    )
    url = models.URLField(max_length=2048, help_text="Substack or GitHub source URL.")
    card_image = models.URLField(max_length=2048, blank=True)
    body = models.TextField(
        blank=True, help_text="Monthly newsletter content in Markdown."
    )
    preview_headings = models.TextField(
        blank=True,
        help_text="Preview for monthly newsletter listings. One plain-text heading per line.",
    )
    is_public = models.BooleanField(
        default=False, help_text="The content is publicly available, not sponsors only."
    )
    is_draft = models.BooleanField(
        default=False,
        help_text="Hide the entire listing, including its title and link.",
    )
    import_ref = models.TextField(null=True, blank=True, unique=True)
    metadata = models.JSONField(default=dict, blank=True)
    search_document = SearchVectorField(null=True, editable=False)

    class Meta:
        ordering = ("-created", "-pk")
        indexes = [GinIndex(fields=["search_document"])]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if re.fullmatch(r"\d{4}", self.slug):
            raise ValidationError(
                {"slug": "Four-digit slugs are reserved for newsletter year archives."}
            )
        if self.kind == self.Kind.SUBSTACK and self.body:
            raise ValidationError({"body": "Substack issues store metadata only."})
        if self.kind == self.Kind.SPONSOR and self.is_public and not self.body.strip():
            raise ValidationError({"body": "Public sponsor issues need their content."})

    def body_rendered(self):
        body = self.body
        heading = re.match(r"\A\s*# ([^\n]+)\n?", body)
        if heading and heading.group(1).strip() == self.title:
            body = body[heading.end() :]
        return mark_safe(
            markdown(
                body,
                extensions=["extra", "toc"],
                extension_configs={"toc": {"baselevel": 2}},
            )
        )

    def preview_heading_list(self):
        return [
            line.strip() for line in self.preview_headings.splitlines() if line.strip()
        ]

    def get_absolute_url(self):
        from django.urls import reverse

        if self.kind == self.Kind.SPONSOR and self.is_public and self.body.strip():
            return reverse("newsletter_detail", args=[self.slug])
        return self.url

    def edit_url(self):
        from django.urls import reverse

        return reverse("admin:blog_newsletter_change", args=[self.pk])

    def created_unixtimestamp(self):
        return int(self.created.timestamp())

    @property
    def is_searchable(self):
        return self.kind == self.Kind.SPONSOR and self.is_public and not self.is_draft

    def index_components(self):
        if not self.is_searchable:
            return {}
        return {"A": self.title, "C": strip_tags(self.body_rendered())}


class BaseModel(models.Model):
    created = models.DateTimeField(default=timezone.now)
    tags = models.ManyToManyField(Tag, blank=True)
    slug = models.SlugField(max_length=64)
    metadata = JSONField(blank=True, default=dict)
    search_document = SearchVectorField(null=True)
    import_ref = models.TextField(max_length=64, null=True, unique=True)
    card_image = models.CharField(max_length=128, null=True, blank=True)
    series = models.ForeignKey(Series, blank=True, null=True, on_delete=models.PROTECT)
    is_draft = models.BooleanField(default=False)  # P9163

    def created_unixtimestamp(self):
        return int(arrow.get(self.created).timestamp())

    def tag_summary(self):
        return " ".join(t.tag for t in self.tags.all())

    def get_absolute_url(self):
        return "/%d/%s/%d/%s/" % (
            self.created.year,
            MONTHS_3[self.created.month].title(),
            self.created.day,
            self.slug,
        )

    def edit_url(self):
        return "/admin/blog/%s/%d/" % (self.__class__.__name__.lower(), self.id)

    @property
    def series_type(self):
        return self.__class__.__name__.lower()

    def series_title(self):
        return str(self)

    def series_info(self):
        items = self.series.items_oldest_first(defer_entry_body=True)
        keys = [(item.series_type, item.pk) for item in items]
        has_next = False
        start = 1
        # If there are more than 7, only show 3 before and 3 after this one
        if len(items) > 7:
            try:
                this_index = keys.index((self.series_type, self.pk))
            except ValueError:
                this_index = len(items)
            if this_index < 4:
                items = items[:7]
                start = 1
            else:
                items = items[this_index - 3 : this_index + 4]
                start = (this_index - 3) + 1
            has_next = len(keys) > start + len(items) - 1
        return {
            "start": start,
            "items": [
                {
                    "obj": item,
                    "is_current": (item.series_type, item.pk)
                    == (self.series_type, self.pk),
                }
                for item in items
            ],
            "has_next": has_next,
        }

    class Meta:
        abstract = True
        ordering = ("-created",)
        indexes = [GinIndex(fields=["search_document"])]


class Entry(BaseModel):
    slug = models.SlugField(max_length=128)
    replacement_blogmark = models.OneToOneField(
        "Blogmark",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="replacement_entry",
    )
    replacement_note = models.OneToOneField(
        "Note",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="replacement_entry",
    )
    title = models.CharField(max_length=255)
    body = models.TextField()
    tweet_html = models.TextField(
        blank=True,
        null=True,
        help_text="""
        Paste in the embed tweet HTML, minus the script tag,
        to display a tweet in the sidebar next to this entry.
    """.strip(),
    )
    extra_head_html = models.TextField(
        blank=True,
        null=True,
        help_text="""
        Extra HTML to be included in the &lt;head&gt; for this entry
    """.strip(),
    )
    custom_template = models.CharField(max_length=100, null=True, blank=True)
    is_entry = True
    live_timezone = models.CharField(max_length=100, null=True, blank=True)
    poll_live_updates = models.BooleanField(
        default=False,
        help_text=(
            "Live blog mode: open pages check for new live updates every "
            "few seconds. Turn off when the event is over."
        ),
    )

    def next_by_created(self):
        return super().get_next_by_created(is_draft=False)

    def previous_by_created(self):
        return super().get_previous_by_created(is_draft=False)

    def images(self):
        """Extracts images from entry.body"""
        et = ElementTree.fromstring("<entry>%s</entry>" % self.body)
        return [i.attrib for i in et.findall(".//img")]

    def index_components(self):
        return {
            "A": self.title,
            "C": strip_tags(self.body),
            "B": " ".join(self.tags.values_list("tag", flat=True)),
        }

    def multi_paragraph(self):
        return self.body.count("<p") > 1

    def __str__(self):
        return self.title

    class Meta(BaseModel.Meta):
        verbose_name_plural = "Entries"


class LiveUpdate(models.Model):
    created = models.DateTimeField(auto_now_add=True)
    content = models.TextField()
    entry = models.ForeignKey(Entry, related_name="updates", on_delete=models.CASCADE)

    def __str__(self):
        return "{}: {}".format(self.created, self.content)


class Quotation(BaseModel):
    quotation = models.TextField()
    source = models.CharField(max_length=255)
    source_url = models.URLField(
        blank=True,
        null=True,
    )
    context = models.CharField(max_length=255, blank=True, null=True)

    is_quotation = True

    def body(self):
        return mark_safe(markdown(self.quotation))

    def body_strip_tags(self):
        return strip_tags(markdown(self.quotation))

    def context_rendered(self):
        if self.context:
            rendered = markdown(self.context)
            # Remove leading/trailing <p> tag
            if rendered.startswith("<p>") and rendered.endswith("</p>"):
                return mark_safe(rendered[3:-4])
            return mark_safe(rendered)
        else:
            return ""

    def title(self):
        """Mainly a convenience for the comments RSS feed"""
        return "A quote from %s" % escape(self.source)

    def index_components(self):
        return {
            "A": self.quotation,
            "B": " ".join(self.tags.values_list("tag", flat=True)),
            "C": self.source,
        }

    def series_title(self):
        return "Quoting %s" % self.source

    def __str__(self):
        return self.body_strip_tags()


class Blogmark(BaseModel):
    slug = models.SlugField(max_length=128)
    link_url = models.URLField(max_length=512)
    link_title = models.CharField(max_length=255)
    title = models.CharField(
        max_length=255, blank=True, default="", help_text="Optional page title"
    )
    via_url = models.URLField(blank=True, null=True, max_length=512)
    via_title = models.CharField(max_length=255, blank=True, null=True)
    commentary = models.TextField()
    use_markdown = models.BooleanField(
        default=False,
        help_text='Images can use the img element - set width="..." for a specific width and use class="blogmark-image" to center and add a drop shadow.',
    )

    is_blogmark = True

    def index_components(self):
        return {
            "A": self.link_title,
            "B": " ".join(self.tags.values_list("tag", flat=True)),
            "C": self.commentary
            + " "
            + self.link_domain()
            + " "
            + (self.via_title or ""),
        }

    def __str__(self):
        return self.link_title

    def series_title(self):
        return self.title or self.link_title

    def link_domain(self):
        return self.link_url.split("/")[2]

    def body(self):
        if self.use_markdown:
            return mark_safe(markdown(self.commentary))
        return self.commentary

    def word_count(self):
        count = len(self.commentary.split())
        if count == 1:
            return "1 word"
        else:
            return "%d words" % count


class Note(BaseModel):
    slug = models.SlugField(max_length=128)
    body = models.TextField()
    title = models.CharField(
        max_length=255, blank=True, default="", help_text="Optional page title"
    )
    is_note = True

    def body_rendered(self):
        return mark_safe(markdown(self.body))

    def series_title(self):
        if self.title:
            return self.title
        return "Note on {}".format(date_format(self.created, "jS F Y"))

    def index_components(self):
        # Note: 'A' is typically title/headline, 'C' is main body, 'B' is tags
        return {
            "C": self.body,
            "B": " ".join(self.tags.values_list("tag", flat=True)),
        }

    def __str__(self):
        # Return first 50 chars as string representation
        if len(self.body) > 50:
            return self.body[:50] + "..."
        return self.body

    class Meta(BaseModel.Meta):
        verbose_name_plural = "Notes"


class Beat(BaseModel):
    """
    A slim timeline event pointing at something external (or internal by URL).
    Inherits: created, slug, tags (M2M), metadata (JSON), is_draft,
              search_document, card_image, series FK.
    """

    class BeatType(models.TextChoices):
        RELEASE = "release", "Release"
        TIL = "til", "TIL"
        TIL_UPDATE = "til_update", "TIL updated"
        RESEARCH = "research", "Research"
        TOOL = "tool", "Tool"
        MUSEUM = "museum", "Museum"
        SIGHTING = "sighting", "Sighting"
        COMMENT = "comment", "Comment"

    BEAT_TYPE_PLURALS = {
        "release": "Releases",
        "til": "TILs",
        "til_update": "TIL updates",
        "research": "Research",
        "tool": "Tools",
        "museum": "Museums",
        "sighting": "Sightings",
        "comment": "Comments",
    }

    beat_type = models.CharField(max_length=20, choices=BeatType.choices, db_index=True)

    # The linked title — what appears as the clickable text in the timeline
    title = models.CharField(max_length=500)

    # Where it points
    url = models.URLField(max_length=1000)

    # Optional one-liner on the same row as the title.
    commentary = models.CharField(max_length=500, blank=True)

    # Optional image
    image_url = models.URLField(max_length=1000, blank=True, null=True)
    image_alt = models.CharField(max_length=500, blank=True, null=True)

    # Optional longer note (rendered as markdown)
    note = models.TextField(blank=True)

    is_beat = True

    def note_rendered(self):
        if self.note:
            return mark_safe(markdown(self.note))
        return ""

    def sighting_location_display(self):
        """Return location.display_name from metadata, or empty string."""
        location = (self.metadata or {}).get("location") or {}
        return location.get("display_name") or ""

    def sighting_commentary_with_location(self):
        """Commentary with ", in <location>" appended when available."""
        location = self.sighting_location_display()
        if self.commentary and location:
            return "{}, in {}".format(self.commentary, location)
        if location:
            return "in {}".format(location)
        return self.commentary

    def sighting_feed_html(self):
        """HTML used for sighting beats in atom feeds: embedded photos,
        followed by commentary and an optional note. Falls back to a
        title-link if metadata is missing."""
        parts = []
        for obs in (self.metadata or {}).get("observations") or []:
            name = obs.get("common_name") or obs.get("scientific_name") or ""
            for photo in obs.get("photos") or []:
                large = photo.get("large_url") or photo.get("small_url") or ""
                if not large:
                    continue
                parts.append(
                    '<p><img src="{}" alt="{}"></p>'.format(escape(large), escape(name))
                )
        commit = self.sighting_commentary_with_location()
        if commit:
            parts.append("<p>{}</p>".format(escape(commit)))
        if self.note:
            parts.append(self.note_rendered())
        if not parts:
            parts.append(
                '<p><a href="{}">{}</a></p>'.format(
                    escape(self.url), escape(self.title)
                )
            )
        return mark_safe("".join(parts))

    def sighting_time_range(self):
        """Format the sighting time range from metadata started_at/ended_at.

        Returns "10:23 AM" for a single moment, "9:15 AM – 5:42 PM" for a
        same-day range, or "9:15 AM – 15 Mar 5:42 PM" for a cross-day range.
        Falls back to the created timestamp when metadata is missing.
        """
        from dateutil.parser import parse as parse_datetime

        md = self.metadata or {}
        start = md.get("started_at")
        end = md.get("ended_at")
        if not start:
            return self.created.strftime("%-I:%M %p")
        s = parse_datetime(start)
        if not end or end == start:
            return s.strftime("%-I:%M %p")
        e = parse_datetime(end)
        if s.date() == e.date():
            return "{} – {}".format(s.strftime("%-I:%M %p"), e.strftime("%-I:%M %p"))
        return "{} – {} {}".format(
            s.strftime("%-I:%M %p"),
            e.strftime("%-d %b"),
            e.strftime("%-I:%M %p"),
        )

    def sighting_photo_count(self):
        """Total number of photos across all observations in this sighting."""
        count = 0
        for obs in (self.metadata or {}).get("observations") or []:
            count += len(obs.get("photos") or [])
        return count

    @staticmethod
    def comment_domain_for_url(url):
        """Lowercased domain of url with any leading 'www.' stripped, or ''."""
        netloc = (urlparse(url or "").netloc or "").lower()
        return netloc[4:] if netloc.startswith("www.") else netloc

    def comment_site(self):
        """Site name from metadata, falling back to the domain of url."""
        site = (self.metadata or {}).get("comment_site") or ""
        return site or self.comment_domain_for_url(self.url)

    def comment_thread_url(self):
        """URL of the thread the comment was posted on, falling back to url."""
        return (self.metadata or {}).get("thread_url") or self.url

    def comment_favicon_url(self):
        """Google favicon service URL for the comment's site, or ''."""
        domain = self.comment_domain_for_url(self.url) or self.comment_domain_for_url(
            self.comment_thread_url()
        )
        if not domain:
            return ""
        return "https://www.google.com/s2/favicons?domain={}&sz=128".format(
            quote(domain)
        )

    def comment_feed_html(self):
        """HTML used for comment beats in atom feeds: a line linking to the
        comment and the thread it was posted on, optional commentary for
        context, then the full comment text (from note)."""
        parts = [
            '<p><a href="{}">My comment</a> on <a href="{}">{}</a> &mdash; {}.</p>'.format(
                escape(self.url),
                escape(self.comment_thread_url()),
                escape(self.title),
                escape(self.comment_site()),
            )
        ]
        if self.commentary:
            parts.append("<p><em>{}</em></p>".format(escape(self.commentary)))
        if self.note:
            parts.append(self.note_rendered())
        return mark_safe("".join(parts))

    def index_components(self):
        return {
            "A": self.title,
            "B": " ".join(self.tags.values_list("tag", flat=True)),
            "C": " ".join(filter(None, [self.commentary, self.note])),
        }

    def __str__(self):
        return f"{self.get_beat_type_display()}: {self.title}"

    class Meta(BaseModel.Meta):
        ordering = ["-created"]
        indexes = BaseModel.Meta.indexes + [
            models.Index(fields=["beat_type", "created"]),
        ]


class Photo(models.Model):
    flickr_id = models.CharField(max_length=32)
    server = models.CharField(max_length=8)
    secret = models.CharField(max_length=32)
    title = models.CharField(max_length=255, blank=True, null=True)
    longitude = models.CharField(max_length=32, blank=True, null=True)
    latitude = models.CharField(max_length=32, blank=True, null=True)
    created = models.DateTimeField()

    def __str__(self):
        return self.title

    def photopage(self):
        return "http://www.flickr.com/photo.gne?id=%s" % self.flickr_id

    def url_s(self):
        return "http://static.flickr.com/%s/%s_%s_s.jpg" % (
            self.server,
            self.flickr_id,
            self.secret,
        )

    def view_thumb(self):
        return '<a href="%s"><img src="%s" width="75" height="75" /></a>' % (
            self.photopage(),
            self.url_s(),
        )


class Photoset(models.Model):
    flickr_id = models.CharField(max_length=32)
    title = models.CharField(max_length=255, blank=True, null=True)
    description = models.TextField()
    photos = models.ManyToManyField(
        Photo,
        related_name="in_photoset",
    )
    primary = models.ForeignKey(Photo, on_delete=models.CASCADE)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return "http://www.flickr.com/photos/simon/sets/%s/" % self.flickr_id

    def view_thumb(self):
        return '<a href="%s"><img src="%s" width="75" height="75" /></a>' % (
            self.primary.photopage(),
            self.primary.url_s(),
        )

    def has_map(self):
        return self.photos.filter(longitude__isnull=False).count() > 0


BAD_WORDS = (
    "viagra",
    "cialis",
    "poker",
    "levitra",
    "casino",
    "ifrance.com",
    "phentermine",
    "plasmatics.com",
    "xenical",
    "sohbet",
    "oyuna",
    "oyunlar",
)

SPAM_STATUS_OPTIONS = (
    ("normal", "Not suspected"),
    ("approved", "Approved"),
    ("suspected", "Suspected"),
    ("spam", "SPAM"),
)

COMMENTS_ALLOWED_ON = ("entry", "blogmark", "quotation", "note")


class Comment(models.Model):
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField(db_index=True)
    item = GenericForeignKey()
    # The comment
    body = models.TextField()
    created = models.DateTimeField()
    # Author information
    name = models.CharField(max_length=50)
    url = models.URLField(max_length=255, blank=True, null=True)
    email = models.CharField(max_length=50, blank=True, null=True)
    openid = models.CharField(max_length=255, blank=True, null=True)
    ip = models.GenericIPAddressField()
    # Spam filtering
    spam_status = models.CharField(max_length=16, choices=SPAM_STATUS_OPTIONS)
    visible_on_site = models.BooleanField(default=True, db_index=True)
    spam_reason = models.TextField()

    def get_absolute_url(self):
        return "/%d/%s/%d/%s/#c%d" % (
            self.item.created.year,
            MONTHS_3[self.item.created.month].title(),
            self.item.created.day,
            self.item.slug,
            self.id,
        )

    def edit_url(self):
        return "/admin/blog/comment/%d/" % self.id

    def __str__(self):
        return '%s on "%s"' % (self.name, self.item)

    def admin_summary(self):
        return '<b>%s</b><br><span style="color: black;">%s</span>' % (
            escape(str(self)),
            escape(self.body[:200]),
        )

    admin_summary.allow_tags = True
    admin_summary.short_description = "Comment"

    def on_link(self):
        return '<a href="%s">%s</a>(<a href="%s">#</a>)' % (
            self.item.get_absolute_url(),
            self.content_type.name.title(),
            self.get_absolute_url(),
        )

    on_link.allow_tags = True
    on_link.short_description = "On"

    def ip_link(self):
        return '<a href="/admin/blog/comment/?ip__exact=%s">%s</a>' % (self.ip, self.ip)

    ip_link.allow_tags = True
    ip_link.short_description = "IP"

    def spam_status_options(self):
        bits = []
        bits.append(self.get_spam_status_display())
        bits.append("<br>")
        bits.append(
            '<form class="flagspam" action="/admin/flagspam/" ' + ' method="post">'
        )
        bits.append('<input type="hidden" name="id" value="%s">' % self.id)
        bits.append(
            '<input type="submit" class="submit" '
            + 'name="flag_as_spam" value="SPAM"> '
        )
        bits.append(
            '<input type="submit" class="submit" '
            + 'name="flag_as_approved" value="OK">'
        )
        bits.append("</form>")
        return "".join(bits)

    spam_status_options.allow_tags = True
    spam_status_options.short_description = "Spam status"

    class Meta:
        ordering = ("-created",)
        get_latest_by = "created"


def load_mixed_objects(dicts):
    """
    Takes a list of dictionaries, each of which must at least have a 'type'
    and a 'pk' key. Returns a list of ORM objects of those various types.

    Each returned ORM object has a .original_dict attribute populated.
    """
    from guides.models import Chapter as GuidesChapter

    to_fetch = {}
    for d in dicts:
        to_fetch.setdefault(d["type"], set()).add(d["pk"])
    fetched = {}
    for key, model in (
        ("blogmark", Blogmark),
        ("entry", Entry),
        ("quotation", Quotation),
        ("note", Note),
        ("beat", Beat),
        ("chapter", GuidesChapter),
        ("newsletter", Newsletter),
    ):
        ids = to_fetch.get(key) or []
        if key == "newsletter":
            objects = model.objects.filter(pk__in=ids)
        elif key == "chapter":
            objects = (
                model.objects.select_related("guide")
                .prefetch_related("tags")
                .filter(pk__in=ids)
            )
        else:
            objects = model.objects.prefetch_related("tags").filter(pk__in=ids)
        for obj in objects:
            fetched[(key, obj.pk)] = obj
    # Build list in same order as dicts argument
    to_return = []
    for d in dicts:
        item = fetched.get((d["type"], d["pk"])) or None
        if item:
            item.original_dict = d
        to_return.append(item)
    return to_return


# Monkey-patch the auto-generated ManyToMany through models for tags to provide
# meaningful __str__ representations with clickable admin links. This improves
# the Django admin delete confirmation page for tags.
from django.utils.html import format_html


def _make_tag_through_str(field_name, admin_url_name, display_fn):
    """Create a __str__ method for a tag through model with admin link."""

    def __str__(self):
        obj = getattr(self, field_name)
        return format_html(
            '{}: <a href="/admin/blog/{}/{}/change/">{}</a>',
            field_name.title(),
            admin_url_name,
            obj.pk,
            display_fn(obj),
        )

    return __str__


for model, field_name, admin_url_name, display_fn in [
    (Entry, "entry", "entry", lambda o: o.title),
    (Blogmark, "blogmark", "blogmark", lambda o: o.link_title),
    (Quotation, "quotation", "quotation", lambda o: o.source),
    (
        Note,
        "note",
        "note",
        lambda o: o.body[:50] + "..." if len(o.body) > 50 else o.body,
    ),
    (Beat, "beat", "beat", lambda o: o.title),
]:
    model.tags.through.__str__ = _make_tag_through_str(
        field_name, admin_url_name, display_fn
    )
