#!/usr/bin/env python3
"""Регрессионные проверки нормализации и фильтра обновлений. Запуск: python test_monitor.py"""
import sys
import types
import unittest
import contextlib
import io
from unittest import mock


def _install_stubs() -> None:
    """monitor.py тянет сетевые библиотеки; для проверок чистых функций достаточно заглушек."""
    def module(name: str, **attrs) -> None:
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        sys.modules[name] = mod

    try:
        import requests  # noqa: F401
    except ImportError:
        module("requests", get=lambda *a, **k: None, post=lambda *a, **k: None)

    try:
        import bs4  # noqa: F401
    except ImportError:
        module("bs4", BeautifulSoup=type("BeautifulSoup", (), {}))

    try:
        import feedparser  # noqa: F401
    except ImportError:
        module("feedparser")

    try:
        from ddgs import DDGS  # noqa: F401
    except ImportError:
        module("ddgs", DDGS=type("DDGS", (), {}))

    try:
        from openai import OpenAI  # noqa: F401
    except ImportError:
        module("openai", OpenAI=type("OpenAI", (), {}))


_install_stubs()
import monitor  # noqa: E402


class NormalizationTests(unittest.TestCase):
    def test_unicode_spaces_in_service_name(self):
        self.assertEqual(monitor.service_name_key("Veo 3"), "veo3")
        self.assertEqual(monitor.service_name_key("Veo\u202f3"), "veo3")

    def test_brand_noise_and_brackets(self):
        self.assertEqual(monitor.service_name_key("MagicShot AI Brand Studio"), "magicshot")
        self.assertEqual(monitor.service_name_key("Canva AI Video Generator"), "canva")
        self.assertEqual(monitor.service_name_key("Kling AI (бесплатный доступ)"), "kling")

    def test_model_keys(self):
        self.assertEqual(monitor.model_key("Google Veo 3"), "veo3")
        self.assertEqual(monitor.model_key("Veo 3"), "veo3")
        self.assertEqual(monitor.model_key("Veo\u202f3"), "veo3")
        self.assertEqual(monitor.model_key("Veo 3.0"), "veo3")
        self.assertEqual(monitor.model_key("Kling AI 3.0 Omni"), "kling3omni")
        self.assertEqual(monitor.model_key("MiniMax Hailuo 02"), "hailuo02")
        self.assertEqual(monitor.model_key("Hailuo 02"), "hailuo02")
        self.assertNotEqual(monitor.model_key("Veo 3"), monitor.model_key("Veo 3.1"))

    def test_mode_keys(self):
        self.assertEqual(monitor.mode_key("Text-to-Video"), "text-to-video")
        self.assertEqual(monitor.mode_key("text to video"), "text-to-video")
        self.assertEqual(monitor.mode_key("нативный звук"), "native-audio")
        self.assertEqual(monitor.mode_key("Native Audio"), "native-audio")
        self.assertEqual(monitor.mode_key("Image-to-Video"), "image-to-video")
        self.assertEqual(monitor.mode_key("image to video"), "image-to-video")

    def test_signature_normalization(self):
        old = {"nums": ["5"], "models": ["google veo 3"], "modes": ["Image-to-Video"],
               "quota": "monthly", "access": "free"}
        new = {"nums": ["5"], "models": ["veo 3"], "modes": ["image to video"],
               "quota": "monthly", "access": "free"}
        self.assertEqual(monitor.normalize_signature(old), monitor.normalize_signature(new))


class UpdateFilterTests(unittest.TestCase):
    def _filter(self, item, seen):
        kept, dropped = monitor.filter_unconfirmed_updates([item], seen)
        return bool(kept), dropped

    def test_veo_repost_with_removed_mode_is_dropped(self):
        # Реальный случай 24.12: Veo 3 уже отправлялся, в отчёте снова «запущен пробный доступ»,
        # а проверка сайта в этот раз не увидела режим «нативный звук».
        seen = [{
            "name": "Veo 3", "domain": "gemini.google.com", "date": "2026-12-23",
            "sig": {"nums": [], "models": ["veo"], "modes": ["text-to-video", "нативный звук"],
                    "quota": "trial", "access": "trial"},
        }]
        item = {
            "name": "Veo\u202f3", "url": "https://gemini.google.com", "change": "updated",
            "what_changed": "Запущен бесплатный пробный доступ к Veo 3.",
            "free_limits": "Бесплатный пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": ["Veo"], "modes": ["Text-to-Video"],
        }
        kept, dropped = self._filter(item, seen)
        self.assertFalse(kept)
        self.assertIn("условия не изменились по существу", dropped[0])

    def test_canva_model_label_noise_is_dropped(self):
        # Реальный случай 24.12: «google veo 3» -> «veo 3» — одна модель, не обновление.
        seen = [{
            "name": "Canva AI Video Generator", "domain": "canva.com", "date": "2026-12-19",
            "sig": {"nums": ["5"], "models": ["google veo 3"], "modes": ["image-to-video"],
                    "quota": "monthly", "access": "free"},
        }]
        item = {
            "name": "Canva AI Video Generator", "url": "https://www.canva.com/", "change": "updated",
            "what_changed": "Canva AI Video Generator изменил свои бесплатные лимиты.",
            "free_limits": "5 бесплатных генераций", "quota_type": "monthly", "access_type": "free",
            "models": ["veo 3"], "modes": ["Image-to-Video"],
        }
        kept, dropped = self._filter(item, seen)
        self.assertFalse(kept)
        self.assertIn("условия не изменились", dropped[0])

    def test_confirmed_limit_change_is_kept(self):
        seen = [{
            "name": "Remipop AI Video Generator", "domain": "remipop.com", "date": "2026-12-19",
            "sig": {"nums": ["1"], "models": [], "modes": ["image-to-video", "text-to-video"],
                    "quota": "не указано", "access": "free"},
        }]
        item = {
            "name": "Remipop AI Video Generator", "url": "https://remipop.com/", "change": "updated",
            "what_changed": "Бесплатный лимит увеличен с 1 до 5 генераций.",
            "free_limits": "5 бесплатных генераций", "quota_type": "не указано", "access_type": "free",
            "models": [], "modes": ["Image-to-Video", "Text-to-Video"],
        }
        kept, dropped = self._filter(item, seen)
        self.assertTrue(kept, dropped)

    def test_limit_change_without_concrete_claim_is_dropped(self):
        seen = [{
            "name": "Remipop AI Video Generator", "domain": "remipop.com",
            "sig": {"nums": ["1"], "models": [], "modes": ["image-to-video"],
                    "quota": "не указано", "access": "free"},
        }]
        item = {
            "name": "Remipop AI Video Generator", "url": "https://remipop.com/", "change": "updated",
            "what_changed": "Обновились условия бесплатного доступа.",
            "free_limits": "5 бесплатных генераций", "quota_type": "не указано", "access_type": "free",
            "models": [], "modes": ["Image-to-Video"],
        }
        kept, _ = self._filter(item, seen)
        self.assertFalse(kept)

    def test_feature_addition_named_in_claim_is_kept(self):
        seen = [{
            "name": "Kling AI", "domain": "klingai.com",
            "sig": {"nums": [], "models": ["kling"], "modes": ["text-to-video"],
                    "quota": "trial", "access": "trial"},
        }]
        item = {
            "name": "Kling AI", "url": "https://klingai.com/", "change": "updated",
            "what_changed": "Добавлен режим нативного звука.",
            "free_limits": "Пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": ["Kling"], "modes": ["Text-to-Video", "нативный звук"],
        }
        kept, dropped = self._filter(item, seen)
        self.assertTrue(kept, dropped)

    def test_feature_addition_with_generic_claim_is_dropped(self):
        seen = [{
            "name": "Kling AI", "domain": "klingai.com",
            "sig": {"nums": [], "models": ["kling"], "modes": ["text-to-video"],
                    "quota": "trial", "access": "trial"},
        }]
        item = {
            "name": "Kling AI", "url": "https://klingai.com/", "change": "updated",
            "what_changed": "Обновились условия бесплатного доступа.",
            "free_limits": "Пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": ["Kling"], "modes": ["Text-to-Video", "нативный звук"],
        }
        kept, _ = self._filter(item, seen)
        self.assertFalse(kept)

    def test_new_feature_named_in_claim(self):
        seen = [{
            "name": "Kling AI", "domain": "klingai.com",
            "sig": {"nums": [], "models": ["kling"], "modes": ["text-to-video"],
                    "quota": "trial", "access": "trial"},
        }]
        item = {
            "name": "Kling AI", "url": "https://klingai.com/", "change": "updated",
            "what_changed": "Добавлена модель Veo 3.",
            "free_limits": "Пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": ["Kling", "Google Veo 3"], "modes": ["Text-to-Video"],
        }
        kept, dropped = self._filter(item, seen)
        self.assertTrue(kept, dropped)

    def test_unknown_to_known_is_not_an_update(self):
        seen = [{
            "name": "Service", "domain": "service.com",
            "sig": {"nums": [], "models": [], "modes": [], "quota": "не указано", "access": "trial"},
        }]
        item = {
            "name": "Service", "url": "https://service.com/", "change": "updated",
            "what_changed": "Появился бесплатный пробный доступ.",
            "free_limits": "Пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": [], "modes": [],
        }
        kept, _ = self._filter(item, seen)
        self.assertFalse(kept)

    def test_removal_only_is_dropped(self):
        seen = [{
            "name": "Service", "domain": "service.com",
            "sig": {"nums": [], "models": [], "modes": ["text-to-video", "нативный звук"],
                    "quota": "trial", "access": "trial"},
        }]
        item = {
            "name": "Service", "url": "https://service.com/", "change": "updated",
            "what_changed": "Убран режим нативного звука.",
            "free_limits": "Пробный доступ", "quota_type": "trial", "access_type": "trial",
            "models": [], "modes": ["Text-to-Video"],
        }
        kept, _ = self._filter(item, seen)
        self.assertFalse(kept)

    def test_legacy_entry_without_signature_is_dropped(self):
        seen = [{"name": "Old Service", "domain": "old.com", "date": "2026-11-01"}]
        item = {
            "name": "Old Service", "url": "https://old.com/", "change": "updated",
            "what_changed": "Обновились условия.", "free_limits": "10 кредитов",
            "quota_type": "trial", "access_type": "trial", "models": [], "modes": [],
        }
        kept, dropped = self._filter(item, seen)
        self.assertFalse(kept)
        self.assertIn("нет отпечатка", dropped[0])

    def test_seen_update_promoted_to_new_when_not_seen(self):
        item = {
            "name": "Brand New", "url": "https://brandnew.com/", "change": "updated",
            "what_changed": "Запуск.", "quota_type": "trial", "access_type": "trial",
        }
        kept, dropped = self._filter(item, [])
        self.assertTrue(kept)
        self.assertEqual(item["change"], "new")
        self.assertFalse(dropped)

    def test_dedupe_seen_normalizes_signature(self):
        seen = [
            {"name": "Veo 3", "domain": "gemini.google.com", "date": "2026-12-23",
             "sig": {"nums": [], "models": ["google veo 3"], "modes": ["Text-to-Video"],
                     "quota": "trial", "access": "trial"}},
            {"name": "Veo\u202f3", "domain": "gemini.google.com", "date": "2026-12-24",
             "sig": {"nums": [], "models": ["veo3"], "modes": ["text-to-video"],
                     "quota": "trial", "access": "trial"}},
        ]
        out = monitor.dedupe_seen(seen)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "Veo\u202f3")
        self.assertEqual(out[0]["sig"]["models"], ["veo3"])
        self.assertEqual(out[0]["sig"]["modes"], ["text-to-video"])


class MainFlowTests(unittest.TestCase):
    def test_duplicate_update_does_not_reach_telegram(self):
        """Сквозная проверка: оба повтора из сообщения 24.12 не должны дойти до отправки."""
        seen = [
            {
                "name": "Veo 3", "domain": "gemini.google.com", "date": "2026-12-23",
                "sig": {"nums": [], "models": ["veo"], "modes": ["text-to-video", "нативный звук"],
                        "quota": "trial", "access": "trial"},
            },
            {
                "name": "Canva AI Video Generator", "domain": "canva.com", "date": "2026-12-19",
                "sig": {"nums": ["5"], "models": ["google veo 3"], "modes": ["image-to-video"],
                        "quota": "monthly", "access": "free"},
            },
        ]
        data = {
            "has_news": True,
            "headline": "Обновления бесплатных условий",
            "summary": "Veo 3 и Canva.",
            "items": [
                {
                    "name": "Veo\u202f3", "url": "https://gemini.google.com", "change": "updated",
                    "what_changed": "Запущен бесплатный пробный доступ к Veo 3.",
                    "free_limits": "Бесплатный пробный доступ", "quota_type": "trial",
                    "access_type": "trial", "models": ["Veo"], "modes": ["Text-to-Video"],
                },
                {
                    "name": "Canva AI Video Generator", "url": "https://www.canva.com/",
                    "change": "updated",
                    "what_changed": "Canva AI Video Generator изменил свои бесплатные лимиты.",
                    "free_limits": "5 бесплатных генераций", "quota_type": "monthly",
                    "access_type": "free", "models": ["veo 3"], "modes": ["Image-to-Video"],
                },
            ],
            "details": [],
        }

        with mock.patch.object(monitor, "load_state", return_value={"seen": seen}), \
                mock.patch.object(monitor, "search_and_parse", return_value=[]), \
                mock.patch.object(monitor, "drop_seen_dev", side_effect=lambda results, _seen: results), \
                mock.patch.object(monitor, "enrich_news"), \
                mock.patch.object(monitor, "ask_groq", return_value=data), \
                mock.patch.object(monitor, "verify_items"), \
                mock.patch.object(monitor, "send_telegram") as send, \
                mock.patch.object(monitor, "save_state") as save, \
                mock.patch.object(monitor, "DRY_RUN", False):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                monitor.main()

        send.assert_not_called()
        save.assert_not_called()
        self.assertIn("Пропущены повторные", out.getvalue())
        self.assertIn("Все найденные сервисы уже отправлялись ранее", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
