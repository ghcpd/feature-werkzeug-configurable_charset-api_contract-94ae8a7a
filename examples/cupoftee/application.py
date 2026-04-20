import json
import time
from collections import defaultdict
from os import path
from threading import Lock
from threading import Thread

from jinja2 import Environment
from jinja2 import PackageLoader
from werkzeug.exceptions import HTTPException
from werkzeug.exceptions import NotFound
from werkzeug.middleware.shared_data import SharedDataMiddleware
from werkzeug.routing import Map
from werkzeug.routing import Rule
from werkzeug.wrappers import Request
from werkzeug.wrappers import Response

from .db import Database
from .network import ServerBrowser


templates = path.join(path.dirname(__file__), "templates")
pages = {}
url_map = Map([Rule("/shared/<file>", endpoint="shared")])


class RequestStats:
    """Track request statistics across the application."""

    def __init__(self):
        self._lock = Lock()
        self._endpoint_counts = defaultdict(int)
        self._total_requests = 0
        self._total_time = 0.0
        self._error_counts = defaultdict(int)

    def record(self, endpoint, elapsed, status_code=200):
        with self._lock:
            self._endpoint_counts[endpoint] += 1
            self._total_requests += 1
            self._total_time += elapsed
            if status_code >= 400:
                self._error_counts[status_code] += 1

    @property
    def total_requests(self):
        return self._total_requests

    @property
    def avg_response_time(self):
        if self._total_requests == 0:
            return 0.0
        return self._total_time / self._total_requests

    @property
    def error_rate(self):
        if self._total_requests == 0:
            return 0.0
        total_errors = sum(self._error_counts.values())
        return total_errors / self._total_requests

    def get_endpoint_stats(self):
        with self._lock:
            return dict(self._endpoint_counts)


def make_app(database, interval=120, enable_stats=True):
    cup = Cup(database, interval, enable_stats=enable_stats)
    return SharedDataMiddleware(
        cup,
        {"/shared": path.join(path.dirname(__file__), "shared")},
    )


class PageMeta(type):
    def __init__(cls, name, bases, d):
        type.__init__(cls, name, bases, d)
        if d.get("url_rule") is not None:
            pages[cls.identifier] = cls
            url_map.add(
                Rule(cls.url_rule, endpoint=cls.identifier, **cls.url_arguments)
            )

    @property
    def identifier(cls):
        return cls.__name__.lower()


def _with_metaclass(meta, *bases):
    """Create a base class with a metaclass."""

    class metaclass(type):
        def __new__(metacls, name, this_bases, d):
            return meta(name, bases, d)

    return type.__new__(metaclass, "temporary_class", (), {})


class Page(_with_metaclass(PageMeta, object)):
    url_arguments = {}

    def __init__(self, cup, request, url_adapter):
        self.cup = cup
        self.request = request
        self.url_adapter = url_adapter
        self.stats = cup.request_stats

    def url_for(self, endpoint, **values):
        return self.url_adapter.build(endpoint, values)

    def process(self):
        pass

    def render_template(self, template=None):
        if template is None:
            template = f"{type(self).identifier}.html"
        context = dict(self.__dict__)
        context.update(
            url_for=self.url_for,
            self=self,
            request_stats=self.stats,
            total_requests=self.stats.total_requests,
        )
        return self.cup.render_template(template, **context)

    def get_response(self):
        body = self.render_template()
        content_type = f"text/html; charset={self.cup.charset}"
        response = Response(body, content_type=content_type)
        response.headers["X-Powered-By"] = "CupOfTee"
        return response


class Cup:
    def __init__(self, database, interval=120, enable_stats=True, charset="UTF-8"):
        self.jinja_env = Environment(loader=PackageLoader("cupoftee"), autoescape=True)
        self.interval = interval
        self.charset = charset
        self.db = Database(database)
        self.server_browser = ServerBrowser(self)
        self.request_stats = RequestStats()
        self.enable_stats = enable_stats
        self.updater = Thread(None, self.update_server_browser)
        self.updater.daemon = True
        self.updater.start()

    def update_server_browser(self):
        while 1:
            if self.server_browser.sync():
                wait = self.interval
            else:
                wait = self.interval // 2
            time.sleep(wait)

    def dispatch_request(self, request):
        start_time = time.monotonic()
        url_adapter = url_map.bind_to_environ(request.environ)
        try:
            endpoint, values = url_adapter.match()
            page = pages[endpoint](self, request, url_adapter)
            response = page.process(**values)
        except NotFound:
            page = MissingPage(self, request, url_adapter)
            response = page.process()
        except HTTPException as e:
            elapsed = time.monotonic() - start_time
            if self.enable_stats:
                self.request_stats.record(
                    request.path, elapsed, e.code or 500
                )
            return self._make_error_response(request, e)
        response = response or page.get_response()
        elapsed = time.monotonic() - start_time
        if self.enable_stats:
            self.request_stats.record(request.path, elapsed)
        response.headers["X-Request-Time"] = f"{elapsed:.6f}"
        return response

    def _wants_json(self, request):
        """Check if the client prefers JSON responses based on Accept header."""
        accept = request.headers.get("Accept", "")
        if "application/json" in accept:
            if "text/html" not in accept:
                return True
            json_pos = accept.index("application/json")
            html_pos = accept.index("text/html")
            return json_pos < html_pos
        return False

    def _make_error_response(self, request, exc):
        """Create an error response, using JSON if the client prefers it."""
        if self._wants_json(request):
            body = json.dumps(exc.get_json_body())
            return Response(
                body,
                status=exc.code,
                mimetype="application/json",
            )
        return exc

    def __call__(self, environ, start_response):
        request = Request(environ)
        response = self.dispatch_request(request)
        return response(environ, start_response)

    def render_template(self, name, **context):
        template = self.jinja_env.get_template(name)
        return template.render(context)


from cupoftee.pages import MissingPage
