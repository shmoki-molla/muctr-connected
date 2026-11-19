import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from publication_model.server import handler


def test_authenticated_service_only_accepts_bounded_text():
    class Model:
        version = "test"

        def predict(self, text):
            return {"echo": text}

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(Model(), "secret"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:" + str(server.server_port)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(base + "/health")
        assert error.value.code == 401
        request = urllib.request.Request(base + "/extract", data=json.dumps({"text": "Статья"}).encode(),
                                         headers={"Authorization": "Bearer secret"})
        with urllib.request.urlopen(request) as result:
            assert json.load(result) == {"echo": "Статья"}
        request = urllib.request.Request(base + "/extract", data=b'{"text":42}', headers={"Authorization": "Bearer secret"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
