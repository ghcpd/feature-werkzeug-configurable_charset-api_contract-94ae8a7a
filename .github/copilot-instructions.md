# Workflow

The environment variable `DEPS_IMAGE` contains the Docker image with all dependencies pre-installed.
**All project code and tests MUST run inside this container:**

```bash
docker run --rm -v "$(pwd):/repo" -w /repo "$DEPS_IMAGE" python3 -m pytest tests/test_wrappers.py::TestSetCookie::test_httponly tests/test_wrappers.py::TestSetCookie::test_samesite tests/test_wrappers.py::TestSetCookie::test_secure tests/test_wrappers.py::TestSetCookie::test_secure_and_httponly tests/test_wrappers.py::test_base_response tests/test_wrappers.py::test_common_response_descriptors -xvs
```

Do NOT `pip install` on the host — the container already has everything.
Make sure all tests passed after making changes.
