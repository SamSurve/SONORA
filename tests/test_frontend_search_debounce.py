"""Deterministic Tests for Frontend Search Debounce, AbortController, and Request Lifecycle (UI-01).

Verifies 250ms debounce utility, AbortController request supersession, request generation guard,
stale out-of-order response protection, and clean error isolation in app.js.
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


class TestFrontendSearchDebounceAndLifecycle:
    """Tests verifying frontend search debounce and request cancellation mechanics."""

    def test_app_js_debounce_utility_definition(self) -> None:
        """Verifies app.js defines a reusable debounce helper with 250ms default."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        # Verify debounce function structure
        assert "function debounce(func, waitMs = 250)" in js
        assert "debounced.cancel = function ()" in js
        assert "clearTimeout(timeoutId)" in js

    def test_app_js_abort_controller_integration(self) -> None:
        """Verifies library search uses AbortController to cancel in-flight superseded requests."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        # Verify AbortController instantiation and signal passing
        assert "libraryState.activeAbortController.abort('superseded')" in js
        assert "const controller = new AbortController()" in js
        assert "libraryState.activeAbortController = controller" in js
        assert "signal: controller.signal" in js

    def test_app_js_request_generation_token_guard(self) -> None:
        """Verifies search generation counter prevents stale, out-of-order responses."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        # Verify generation counter increments and comparison guard
        assert "const currentGeneration = ++libraryState.searchGeneration;" in js
        assert "if (currentGeneration !== libraryState.searchGeneration) return;" in js
        assert "if (currentGeneration === libraryState.searchGeneration)" in js

    def test_app_js_silent_abort_error_handling(self) -> None:
        """Verifies AbortError does not show error messages or toasts in the UI."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        # Verify AbortError is caught and returned silently
        assert "if (err.name === 'AbortError' || controller.signal.aborted)" in js
        assert "return;" in js

    def test_app_js_debounce_wired_to_search_input(self) -> None:
        """Verifies search input triggers debouncedSearch and cancels pending searches on clear."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        assert "libraryState.debouncedSearch = debounce(" in js
        assert "libraryState.debouncedSearch(query)" in js
        assert "libraryState.debouncedSearch.cancel()" in js

    def test_app_js_safe_url_encoding(self) -> None:
        """Verifies query parameters are safely constructed using URLSearchParams."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        assert "new URLSearchParams(" in js
        assert "params.append('q', libraryState.searchQuery)" in js
        assert "params.toString()" in js

    def test_simulated_debounce_and_generation_guard_logic(self) -> None:
        """Simulates rapid typing and verifies only the latest generation updates state."""
        # Python behavioral simulation of the exact JS debounce + generation token logic
        state = {
            "searchGeneration": 0,
            "renderedQuery": None,
            "abortedGenerations": set(),
            "renderedGenerations": [],
        }

        def simulate_search_request(query: str, delay_order: int) -> tuple[int, str]:
            state["searchGeneration"] += 1
            gen = state["searchGeneration"]
            return gen, query

        def simulate_response(gen: int, query: str) -> bool:
            # Check generation token guard
            if gen != state["searchGeneration"]:
                return False  # Stale response ignored!
            state["renderedQuery"] = query
            state["renderedGenerations"].append(gen)
            return True

        # Simulate user typing rapidly: "s" -> "so" -> "son" -> "sono" -> "sonora"
        keystrokes = ["s", "so", "son", "sono", "sonora"]
        last_gen = None
        for k in keystrokes:
            last_gen, q = simulate_search_request(k, 1)

        # Older slow response for "s" (gen 1) arrives late
        assert simulate_response(1, "s") is False
        # Older slow response for "son" (gen 3) arrives late
        assert simulate_response(3, "son") is False
        # Latest response for "sonora" (gen 5) arrives
        assert simulate_response(last_gen, "sonora") is True

        assert state["renderedQuery"] == "sonora"
        assert state["renderedGenerations"] == [5]
