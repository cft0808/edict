"""Tests for RSS images in the morning brief."""
import pathlib
import sys

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import fetch_morning_news as news


@pytest.mark.parametrize(('media', 'expected_image'), [
    ('<media:thumbnail url="https://example.com/thumbnail.jpg"/>', 'thumbnail.jpg'),
    (
        '<media:thumbnail url="https://example.com/thumbnail.jpg"/>'
        '<media:content url="https://example.com/content.jpg"/>',
        'thumbnail.jpg',
    ),
    ('<media:content url="https://example.com/content.jpg"/>', 'content.jpg'),
    ('', 'enclosure.jpg'),
])
def test_morning_brief_preserves_rss_image(monkeypatch, media, expected_image):
    xml = f'''<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
        <channel><item>
            <title>News headline</title>
            <link>https://example.com/article</link>
            <enclosure type="image/jpeg" url="https://example.com/enclosure.jpg"/>
            {media}
        </item></channel>
    </rss>'''
    monkeypatch.setattr(news, 'curl_rss', lambda url: xml)

    items = news.fetch_category('政治', [('Example', 'https://example.com/feed.xml')])

    assert [item['image'] for item in items] == [f'https://example.com/{expected_image}']
