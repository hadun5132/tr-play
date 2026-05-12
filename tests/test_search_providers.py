import os  # 暫時移除環境變數來測設定錯誤
import unittest  # 內建測試框架

from search_providers import ProviderFailure, ProviderRegistry, SerpApiWebSearchProvider  # 被測的 provider 元件


class SearchProviderTests(unittest.TestCase):
    def test_missing_serpapi_key_raises_clear_error(self):
        # Provider setup should fail with a specific configuration error, not a generic exception.
        original = os.environ.pop("SERPAPI_API_KEY", None)
        try:
            with self.assertRaises(ProviderFailure) as context:
                SerpApiWebSearchProvider()
            self.assertEqual(context.exception.code, "missing_config")
            self.assertIn("SERPAPI_API_KEY", context.exception.message)
        finally:
            if original is not None:
                os.environ["SERPAPI_API_KEY"] = original

    def test_registry_requires_both_external_providers(self):
        original_serp = os.environ.pop("SERPAPI_API_KEY", None)
        original_maps = os.environ.pop("GOOGLE_MAPS_API_KEY", None)
        try:
            with self.assertRaises(ProviderFailure):
                ProviderRegistry.from_env()
        finally:
            if original_serp is not None:
                os.environ["SERPAPI_API_KEY"] = original_serp
            if original_maps is not None:
                os.environ["GOOGLE_MAPS_API_KEY"] = original_maps


if __name__ == "__main__":
    unittest.main()
