from http.client import HTTPException, HTTPSConnection


MAX_RESPONSE = 64 * 1024


class ProviderUnavailable(Exception):
    pass


def post(host, path, body, headers):
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ProviderUnavailable()
        content = response.read(MAX_RESPONSE + 1)
        if len(content) > MAX_RESPONSE:
            raise ProviderUnavailable()
        return content
    except (OSError, HTTPException) as exc:
        raise ProviderUnavailable() from exc
    finally:
        connection.close()
