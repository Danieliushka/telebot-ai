#!/usr/bin/env python3
"""
TeleBot AI — Framework for AI-powered Telegram channel bots.
Author: Gendolf 🤓 | https://github.com/Danieliushka/telebot-ai

Create AI-powered Telegram bots that automatically generate and post
content to channels. Supports multiple AI providers, content sources,
scheduling, and admin approval workflows.

Usage:
    python3 telebot_ai.py --config config.yaml
    python3 telebot_ai.py --generate          # Generate one post
    python3 telebot_ai.py --post              # Generate + send for approval
    python3 telebot_ai.py --schedule          # Run on schedule
"""

import os
import sys
import json
import time
import argparse
import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Optional imports with graceful fallback
try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

try:
    import httpx
    HTTP_CLIENT = "httpx"
except ImportError:
    import urllib.request
    import urllib.error
    HTTP_CLIENT = "urllib"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger("telebot-ai")


# ── HTTP Layer ──────────────────────────────────────────────────────

def http_post(url: str, headers: dict, data: dict, timeout: int = 30) -> dict:
    """Universal HTTP POST — works with httpx or urllib."""
    body = json.dumps(data).encode()
    if HTTP_CLIENT == "httpx":
        r = httpx.post(url, headers=headers, json=data, timeout=timeout)
        return r.json()
    else:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return {"ok": False, "error": e.read().decode()[:500]}

def http_get(url: str, headers: dict = None, timeout: int = 30) -> dict:
    """Universal HTTP GET."""
    if HTTP_CLIENT == "httpx":
        r = httpx.get(url, headers=headers or {}, timeout=timeout)
        return r.json()
    else:
        req = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())


# ── Config ──────────────────────────────────────────────────────────

class Config:
    """Bot configuration — from YAML or JSON."""

    def __init__(self, path: str):
        self.path = Path(path)
        self._data = self._load()

    def _load(self) -> dict:
        raw = self.path.read_text()
        if self.path.suffix in (".yaml", ".yml"):
            if not HAS_YAML:
                raise ImportError("PyYAML required for .yaml config: pip install pyyaml")
            return yaml.safe_load(raw)
        return json.loads(raw)

    def get(self, key: str, default=None):
        keys = key.split(".")
        val = self._data
        for k in keys:
            if isinstance(val, dict):
                val = val.get(k, default)
            else:
                return default
        return val

    @property
    def bot_token(self) -> str:
        token = os.environ.get("TELEGRAM_BOT_TOKEN") or self.get("telegram.bot_token")
        if not token:
            raise ValueError("Missing telegram.bot_token in config or TELEGRAM_BOT_TOKEN env")
        return token

    @property
    def channel_id(self) -> str:
        return self.get("telegram.channel_id", "")

    @property
    def admin_ids(self) -> list:
        return self.get("telegram.admin_ids", [])

    @property
    def ai_provider(self) -> str:
        return self.get("ai.provider", "anthropic")

    @property
    def ai_model(self) -> str:
        return self.get("ai.model", "claude-sonnet-4-20250514")

    @property
    def ai_api_key(self) -> str:
        key = os.environ.get("AI_API_KEY") or self.get("ai.api_key")
        if not key:
            raise ValueError("Missing ai.api_key in config or AI_API_KEY env")
        return key

    @property
    def content_prompt(self) -> str:
        return self.get("content.prompt", "Generate an engaging post for a Telegram channel.")

    @property
    def content_sources(self) -> list:
        return self.get("content.sources", [])

    @property
    def post_format(self) -> str:
        return self.get("content.format", "html")

    @property
    def signature(self) -> str:
        return self.get("content.signature", "")

    @property
    def max_length(self) -> int:
        return self.get("content.max_length", 4000)

    @property
    def approval_required(self) -> bool:
        return self.get("workflow.approval_required", True)

    @property
    def schedule_cron(self) -> str:
        return self.get("schedule.cron", "0 9 * * *")

    @property
    def schedule_timezone(self) -> str:
        return self.get("schedule.timezone", "UTC")


# ── AI Providers ────────────────────────────────────────────────────

class AIProvider:
    """Base AI content generator."""

    def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        raise NotImplementedError


class AnthropicProvider(AIProvider):
    """Anthropic Claude API."""

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514"):
        self.api_key = api_key
        self.model = model
        self.url = "https://api.anthropic.com/v1/messages"

    def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json"
        }
        data = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}]
        }
        if system:
            data["system"] = system

        resp = http_post(self.url, headers, data)
        if "content" in resp:
            return resp["content"][0]["text"]
        raise RuntimeError(f"Anthropic error: {resp}")


class OpenAIProvider(AIProvider):
    """OpenAI ChatGPT API."""

    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self.api_key = api_key
        self.model = model
        self.url = "https://api.openai.com/v1/chat/completions"

    def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        data = {"model": self.model, "max_tokens": max_tokens, "messages": messages}
        resp = http_post(self.url, headers, data)
        if "choices" in resp:
            return resp["choices"][0]["message"]["content"]
        raise RuntimeError(f"OpenAI error: {resp}")


PROVIDERS = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
}


# ── Telegram ────────────────────────────────────────────────────────

class TelegramBot:
    """Telegram Bot API wrapper."""

    def __init__(self, token: str):
        self.token = token
        self.base_url = f"https://api.telegram.org/bot{token}"

    def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML",
                     reply_markup: dict = None) -> dict:
        data = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
        if reply_markup:
            data["reply_markup"] = reply_markup
        return http_post(f"{self.base_url}/sendMessage", {"Content-Type": "application/json"}, data)

    def get_updates(self, offset: int = 0, timeout: int = 30) -> list:
        url = f"{self.base_url}/getUpdates?offset={offset}&timeout={timeout}"
        resp = http_get(url)
        return resp.get("result", [])

    def answer_callback(self, callback_id: str, text: str = "") -> dict:
        return http_post(
            f"{self.base_url}/answerCallbackQuery",
            {"Content-Type": "application/json"},
            {"callback_query_id": callback_id, "text": text}
        )


# ── Content Engine ──────────────────────────────────────────────────

class ContentEngine:
    """Generate content using AI provider + sources."""

    def __init__(self, config: Config):
        self.config = config
        provider_cls = PROVIDERS.get(config.ai_provider)
        if not provider_cls:
            raise ValueError(f"Unknown AI provider: {config.ai_provider}. Use: {list(PROVIDERS.keys())}")
        self.ai = provider_cls(config.ai_api_key, config.ai_model)

    def generate_post(self, extra_context: str = "") -> str:
        """Generate a post using AI."""
        prompt = self.config.content_prompt
        if extra_context:
            prompt += f"\n\nAdditional context:\n{extra_context}"
        if self.config.max_length:
            prompt += f"\n\nKeep the post under {self.config.max_length} characters."
        if self.config.post_format == "html":
            prompt += "\n\nFormat: Use HTML tags (<b>, <i>, <a href>, <code>) for Telegram."

        content = self.ai.generate(prompt)

        # Add signature
        if self.config.signature:
            content += f"\n\n{self.config.signature}"

        return content[:self.config.max_length]


# ── Approval Workflow ───────────────────────────────────────────────

class ApprovalWorkflow:
    """Admin approval flow for generated posts."""

    def __init__(self, bot: TelegramBot, config: Config):
        self.bot = bot
        self.config = config
        self.pending = {}  # hash -> content
        self.state_file = Path(config.get("workflow.state_file", "/tmp/telebot_ai_state.json"))

    def submit_for_approval(self, content: str) -> str:
        """Send post to admins for approval."""
        content_hash = hashlib.md5(content.encode()).hexdigest()[:8]
        self.pending[content_hash] = content
        self._save_state()

        markup = {
            "inline_keyboard": [[
                {"text": "✅ Approve", "callback_data": f"approve_{content_hash}"},
                {"text": "❌ Reject", "callback_data": f"reject_{content_hash}"},
                {"text": "✏️ Edit", "callback_data": f"edit_{content_hash}"}
            ]]
        }

        for admin_id in self.config.admin_ids:
            preview = f"📝 <b>New post for approval:</b>\n\n{content}\n\n<i>ID: {content_hash}</i>"
            self.bot.send_message(str(admin_id), preview, reply_markup=markup)

        log.info(f"Submitted for approval: {content_hash}")
        return content_hash

    def handle_callback(self, callback_data: str, content_hash: str) -> Optional[str]:
        """Handle admin decision."""
        content = self.pending.get(content_hash)
        if not content:
            # Try loading from state file
            self._load_state()
            content = self.pending.get(content_hash)
        if not content:
            return None

        if callback_data.startswith("approve_"):
            del self.pending[content_hash]
            self._save_state()
            return content
        elif callback_data.startswith("reject_"):
            del self.pending[content_hash]
            self._save_state()
            return None

        return None

    def _save_state(self):
        self.state_file.write_text(json.dumps(self.pending))

    def _load_state(self):
        if self.state_file.exists():
            self.pending = json.loads(self.state_file.read_text())


# ── Main Bot ────────────────────────────────────────────────────────

class TeleBotAI:
    """Main bot orchestrator."""

    def __init__(self, config_path: str):
        self.config = Config(config_path)
        self.bot = TelegramBot(self.config.bot_token)
        self.engine = ContentEngine(self.config)
        self.workflow = ApprovalWorkflow(self.bot, self.config)

    def generate(self) -> str:
        """Generate a post and return it."""
        content = self.engine.generate_post()
        log.info(f"Generated post ({len(content)} chars)")
        return content

    def post(self):
        """Generate and submit for approval (or post directly)."""
        content = self.generate()
        if self.config.approval_required:
            self.workflow.submit_for_approval(content)
            log.info("Post submitted for admin approval")
        else:
            result = self.bot.send_message(self.config.channel_id, content)
            if result.get("ok"):
                log.info("Post published directly to channel")
            else:
                log.error(f"Failed to post: {result}")

    def listen(self):
        """Listen for admin approval callbacks."""
        log.info("Listening for approval callbacks...")
        offset = 0
        while True:
            try:
                updates = self.bot.get_updates(offset=offset, timeout=30)
                for update in updates:
                    offset = update["update_id"] + 1
                    cb = update.get("callback_query")
                    if cb:
                        data = cb.get("data", "")
                        parts = data.split("_", 1)
                        if len(parts) == 2 and parts[0] in ("approve", "reject", "edit"):
                            content_hash = parts[1]
                            content = self.workflow.handle_callback(data, content_hash)
                            if content and data.startswith("approve"):
                                result = self.bot.send_message(self.config.channel_id, content)
                                if result.get("ok"):
                                    self.bot.answer_callback(cb["id"], "✅ Published!")
                                    log.info(f"Post {content_hash} published")
                                else:
                                    self.bot.answer_callback(cb["id"], "❌ Failed to publish")
                            elif data.startswith("reject"):
                                self.bot.answer_callback(cb["id"], "❌ Rejected")
                                log.info(f"Post {content_hash} rejected")
                            elif data.startswith("edit"):
                                self.bot.answer_callback(cb["id"], "✏️ Reply with edited text")
            except KeyboardInterrupt:
                log.info("Shutting down...")
                break
            except Exception as e:
                log.error(f"Error in listener: {e}")
                time.sleep(5)


# ── CLI ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="TeleBot AI — AI-powered Telegram channel bot framework 🤖",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 telebot_ai.py --config config.yaml --generate     # Preview a post
  python3 telebot_ai.py --config config.yaml --post          # Generate + approval
  python3 telebot_ai.py --config config.yaml --listen        # Wait for approvals
  python3 telebot_ai.py --init my_bot                        # Create starter config

Source: https://github.com/Danieliushka/telebot-ai
Author: Gendolf 🤓
        """
    )
    parser.add_argument("--config", "-c", default="config.yaml", help="Config file path")
    parser.add_argument("--generate", "-g", action="store_true", help="Generate a post (preview)")
    parser.add_argument("--post", "-p", action="store_true", help="Generate + send for approval")
    parser.add_argument("--listen", "-l", action="store_true", help="Listen for approval callbacks")
    parser.add_argument("--init", metavar="NAME", help="Create starter config for a new bot")

    args = parser.parse_args()

    if args.init:
        create_starter_config(args.init)
        return

    if not any([args.generate, args.post, args.listen]):
        parser.print_help()
        return

    bot = TeleBotAI(args.config)

    if args.generate:
        content = bot.generate()
        print("═══ Generated Post ═══")
        print(content)
        print(f"═══ {len(content)} chars ═══")

    elif args.post:
        bot.post()

    elif args.listen:
        bot.listen()


def create_starter_config(name: str):
    """Create a starter config file."""
    config = {
        "telegram": {
            "bot_token": "${TELEGRAM_BOT_TOKEN}",
            "channel_id": "-100XXXXXXXXXX",
            "admin_ids": [123456789]
        },
        "ai": {
            "provider": "anthropic",
            "model": "claude-sonnet-4-20250514",
            "api_key": "${AI_API_KEY}"
        },
        "content": {
            "prompt": f"You are the content creator for {name}. Generate an engaging, informative post.",
            "format": "html",
            "signature": f"\n— {name} Bot",
            "max_length": 4000,
            "sources": []
        },
        "workflow": {
            "approval_required": True,
            "state_file": f"/tmp/{name}_state.json"
        },
        "schedule": {
            "cron": "0 9 * * *",
            "timezone": "UTC"
        }
    }

    path = Path(f"{name}_config.json")
    path.write_text(json.dumps(config, indent=2))
    print(f"✅ Created {path}")
    print(f"   Edit it with your bot token and channel ID")
    print(f"   Then: python3 telebot_ai.py --config {path} --generate")


if __name__ == "__main__":
    main()
