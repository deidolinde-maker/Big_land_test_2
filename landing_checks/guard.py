"""Install on the context before opening the first page, including popups."""
import re
from urllib.parse import parse_qs, urlsplit

ADDRESS = re.compile(r"/wp-json/(?:cf7proxy|landings-address)/v1/(?:streets|houses)/?")
CREATE = re.compile(r"/(?:feedback|orders?|leads?|submit|send_order)(?:/|$)", re.I)
CF7_SCHEMA = re.compile(r"/wp-json/contact-form-7/v1/contact-forms/[0-9]+/feedback/schema/?")
CF7_FEEDBACK = re.compile(r"/wp-json/contact-form-7/v1/contact-forms/[0-9]+/feedback/?")


def cf7_route(url):
    """Identify the operation and form, never treating arbitrary AJAX as feedback."""
    path = url.path.rstrip("/")
    if CF7_SCHEMA.fullmatch(url.path):
        return "rest", "schema", path.split("/")[-3]
    if CF7_FEEDBACK.fullmatch(url.path):
        return "rest", "feedback", path.split("/")[-2]
    if url.path != "/wp-admin/admin-ajax.php":
        return None
    query = parse_qs(url.query, keep_blank_values=True)
    if query.get("action") != ["cf7_proxy_submit_transport"]:
        return None
    key = query.get("cf7_form_id", [])
    operation = query.get("cf7_operation", [])
    if (len(key) != 1 or not re.fullmatch("[0-9]+", key[0])
            or operation not in (["schema"], ["feedback"])):
        return None
    return "ajax", operation[0], key[0]


class Guard:
    def __init__(self, context, url):
        self.origin = urlsplit(url)[:2]
        self.documents = {url.rstrip("/")}
        self.events = []
        self.attempt_details = []
        self.cf7_schemas = set()
        self.blocked_writes = 0
        self.blocked_collect = 0
        self.uis_script_failed = False
        self.interacting = False
        context.on("requestfailed", self.failed)
        context.on("response", self.response)
        context.route("**/*", self.route)
        context.route_web_socket("**/*", lambda ws: ws.close())

    def failed(self, request):
        if request.resource_type == "script" and urlsplit(request.url).hostname == "app.uiscom.ru":
            self.uis_script_failed = True

    def response(self, response):
        url = urlsplit(response.url)
        if response.ok and url[:2] == self.origin and CF7_SCHEMA.fullmatch(url.path):
            self.cf7_schemas.add(url.path.rstrip("/").split("/")[-3])
        if response.status >= 400:
            self.failed(response.request)

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        read = req.method in ("GET", "HEAD", "OPTIONS")
        same = url[:2] == self.origin
        # CF7 loads its validation schema before a form is used.
        if (same and req.method == "GET" and not req.post_data_buffer and not url.query
                and not req.is_navigation_request() and CF7_SCHEMA.fullmatch(path)):
            return route.continue_()
        action = parse_qs(url.query).get("action")
        suggestion = same and req.method == "GET" and not req.post_data_buffer and not req.is_navigation_request() and (
            ADDRESS.fullmatch(path) or
            (path == "/wp-admin/admin-ajax.php" and
             action in (["cf7_proxy_streets"], ["cf7_proxy_houses"]))
        )
        if suggestion:
            return route.continue_()

        document = req.is_navigation_request()
        if read and not CREATE.search(path):
            if document and req.url.rstrip("/") in self.documents:
                self.documents.remove(req.url.rstrip("/"))
                return route.continue_()
            if not document and not (self.interacting and (req.resource_type in ("xhr", "fetch") or
                                                           (url.query and req.resource_type in ("image", "ping")))):
                return route.continue_()

        if not read:
            self.blocked_writes += 1
        # Observed during initial page load, before DOMContentLoaded. Keep
        # blocking the write. During input even this route is a test failure.
        if (same and not self.interacting and req.method == "POST" and req.resource_type == "fetch"
                and path == "/wp-json/secret-landing-access/v2/collect" and not url.query):
            self.blocked_collect += 1
            return route.abort("blockedbyclient")
        # Block analytics during input too, but do not label known counters as leads.
        if not same and url.hostname in {"mc.yandex.ru", "mc.yandex.com", "www.google-analytics.com"}:
            return route.abort("blockedbyclient")
        # Track CF7, ordinary form navigation and unknown fetch/XHR during input.
        if (CREATE.search(path) or (same and not read) or
                (self.interacting and (document or req.resource_type in ("xhr", "fetch")))):
            self.events.append({"method": req.method, "transport": req.resource_type})
            kind = ("cf7_feedback" if same and CF7_FEEDBACK.fullmatch(path) else
                    "navigation" if document else "order_path" if CREATE.search(path) else "unknown")
            self.attempt_details.append({"kind": kind, "same_origin": same, "blocked": True})
        route.abort("blockedbyclient")

    def verify(self):
        if self.events:
            raise AssertionError("Попытка отправки заблокирована")
