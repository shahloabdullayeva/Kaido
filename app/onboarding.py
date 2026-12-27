from html import escape

from .config import config
from .db import execute, one, rows
from .security import hash_password, random_token


def company_bot(user_id):
    user = one("select platform_role from users where id = %s", (user_id,))
    if not user or user["platform_role"]:
        return None
    companies = {r["company_id"] for r in rows("select company_id from memberships where user_id = %s", (user_id,))}
    if not companies or any(c not in config.COMPANY_BOT_TOKENS for c in companies):
        return None
    tokens = {config.COMPANY_BOT_TOKENS[c] for c in companies}
    if len(tokens) != 1:
        return None
    company = next(iter(companies))
    return {"token": tokens.pop(), "username": config.COMPANY_BOT_NAMES.get(company, "")}


def bot_username_for(user_id):
    bot = company_bot(user_id)
    return bot["username"] if bot else config.TELEGRAM_BOT_USERNAME


def link_by_username(chat, send, token=None):
    username = (chat.get("username") or "").lower()
    if chat.get("type") != "private" or not username:
        return False
    users = rows("""select id, name, email, telegram_chat_id, last_login_at from users
                    where lower(telegram_username) = %s and status = 'active'""", (username,))
    if len(users) != 1:
        return False
    user = users[0]
    bot = company_bot(user["id"])
    if (bot["token"] if bot else None) != token:
        return False
    if user["telegram_chat_id"]:
        return False
    execute("update users set telegram_chat_id = %s, updated_at = now() where id = %s", (chat["id"], user["id"]))
    if user["last_login_at"]:
        send(chat["id"], f"Connected. Kaido sign-in codes for {escape(user['name'])} will arrive here.")
        return True
    password = "K" + random_token(12) + "7a"
    execute("update users set password_hash = %s, failed_logins = 0, locked_until = null, updated_at = now() where id = %s",
            (hash_password(password), user["id"]))
    send(chat["id"], "\n".join([
        f"<b>Welcome to Kaido, {escape(user['name'])}</b>",
        f"Sign in at {config.APP_URL}/login",
        f"Email: <code>{escape(user['email'])}</code>",
        f"Temporary password: <code>{password}</code>",
        "Sign-in codes will arrive here. Change the password on the Account page, then delete this message.",
    ]))
    return True
