from motioneye.handlers.base import BaseHandler
from tests.test_handlers import HandlerTestCase


class RobotsTagTest(HandlerTestCase):
    """Search engines are asked to index and follow nothing that motionEye answers
    (#1244), with a header rather than a robots.txt: one that disallows crawling
    keeps them from seeing it and leaves pages indexed already where they are."""

    handler_cls = BaseHandler

    def assertNotIndexed(self, response):
        self.assertEqual('noindex, nofollow', response.headers['X-Robots-Tag'])

    def test_a_handler_answer(self):
        self.assertNotIndexed(self.fetch('/login/'))

    def test_an_error(self):
        response = self.fetch('/no/such/page')

        self.assertEqual(404, response.code)
        self.assertNotIndexed(response)

    def test_a_static_file(self):
        response = self.fetch('/static/img/motioneye-logo.svg')

        self.assertEqual(200, response.code)
        self.assertNotIndexed(response)

    def test_no_robots_txt_that_would_keep_crawlers_out(self):
        response = self.fetch('/robots.txt')

        self.assertEqual(404, response.code)
        self.assertNotIndexed(response)
