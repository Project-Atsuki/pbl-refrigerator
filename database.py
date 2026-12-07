import os
import re
import libsql_client
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TURSO_CONFIG_PATH = os.path.join(BASE_DIR, "turso.txt")


def _load_turso_credentials():
    # 1. Renderなどの環境変数があれば優先して使う
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if url and token:
        return url, token

    # 2. ローカルの turso.txt から読み込む（1行目: URL, 2行目: Token）
    if os.path.exists(TURSO_CONFIG_PATH):
        with open(TURSO_CONFIG_PATH, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f if line.strip()]
            if len(lines) >= 2:
                return lines[0], lines[1]

    raise RuntimeError("Tursoの接続情報が見つかりません。turso.txt または環境変数を設定してください。")


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingredients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        name TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        unit TEXT NOT NULL,
        expiry_date TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recipes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        recipe_text TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recipe_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipe_id INTEGER NOT NULL,
        rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
        created_at TEXT NOT NULL,
        FOREIGN KEY (recipe_id) REFERENCES recipes(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shopping_list (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        quantity TEXT DEFAULT '',
        is_checked INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """
]

_initialized = False


def _get_client():
    url, token = _load_turso_credentials()
    # https:// に変換して同期クライアントで安定接続する
    if url.startswith("libsql://"):
        url = url.replace("libsql://", "https://", 1)
    return libsql_client.create_client_sync(url=url, auth_token=token)


def init_db():
    global _initialized
    client = _get_client()
    try:
        client.execute("PRAGMA foreign_keys = ON")
        for stmt in SCHEMA_STATEMENTS:
            client.execute(stmt)
    finally:
        client.close()
    _initialized = True


def _connect():
    if not _initialized:
        init_db()
    client = _get_client()
    client.execute("PRAGMA foreign_keys = ON")
    return client


# ---------------------------------------------------------------
# ユーザー・アカウント
# ---------------------------------------------------------------

def create_user(user_id, password):
    client = _connect()
    try:
        password_hash = generate_password_hash(password)
        client.execute(
            "INSERT INTO users (user_id, password_hash) VALUES (?, ?)",
            [user_id, password_hash]
        )
        return True
    except Exception as e:
        if "UNIQUE constraint failed" in str(e) or "IntegrityError" in str(e):
            return False
        raise
    finally:
        client.close()


def verify_user(user_id, password):
    client = _connect()
    try:
        rs = client.execute(
            "SELECT password_hash FROM users WHERE user_id = ?",
            [user_id]
        )
        if not rs.rows:
            return False
        return check_password_hash(rs.rows[0][0], password)
    finally:
        client.close()


# ---------------------------------------------------------------
# 食材
# ---------------------------------------------------------------

def get_ingredients(user_id):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT id, name, quantity, unit, expiry_date
            FROM ingredients
            WHERE user_id = ?
            """,
            [user_id]
        )
        return [tuple(row) for row in rs.rows]
    finally:
        client.close()


def add_ingredient(user_id, name, quantity, unit, expiry_date):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT id, quantity
            FROM ingredients
            WHERE user_id = ?
            AND name = ?
            AND expiry_date = ?
            AND unit = ?
            """,
            [user_id, name, expiry_date, unit]
        )

        if rs.rows:
            existing = rs.rows[0]
            client.execute(
                """
                UPDATE ingredients
                SET quantity = ?
                WHERE id = ?
                AND user_id = ?
                """,
                [existing[1] + quantity, existing[0], user_id]
            )
        else:
            client.execute(
                """
                INSERT INTO ingredients
                (user_id, name, quantity, unit, expiry_date)
                VALUES (?, ?, ?, ?, ?)
                """,
                [user_id, name, quantity, unit, expiry_date]
            )
    finally:
        client.close()


def delete_ingredient(user_id, ingredient_id):
    client = _connect()
    try:
        client.execute(
            "DELETE FROM ingredients WHERE id = ? AND user_id = ?",
            [ingredient_id, user_id]
        )
    finally:
        client.close()


def update_ingredient_quantity(user_id, ingredient_id, new_quantity):
    client = _connect()
    try:
        if new_quantity <= 0:
            client.execute(
                "DELETE FROM ingredients WHERE id = ? AND user_id = ?",
                [ingredient_id, user_id]
            )
        else:
            client.execute(
                "UPDATE ingredients SET quantity = ? WHERE id = ? AND user_id = ?",
                [new_quantity, ingredient_id, user_id]
            )
    finally:
        client.close()


def increase_ingredient(user_id, ingredient_id, amount):
    client = _connect()
    try:
        client.execute(
            "UPDATE ingredients SET quantity = quantity + ? WHERE id = ? AND user_id = ?",
            [amount, ingredient_id, user_id]
        )
    finally:
        client.close()


def consume_ingredient(user_id, ingredient_id, amount=1):
    client = _connect()
    try:
        rs = client.execute(
            "SELECT quantity FROM ingredients WHERE id = ? AND user_id = ?",
            [ingredient_id, user_id]
        )
        if rs.rows:
            new_quantity = round(rs.rows[0][0] - amount, 2)
            if new_quantity <= 0:
                client.execute(
                    "DELETE FROM ingredients WHERE id = ? AND user_id = ?",
                    [ingredient_id, user_id]
                )
            else:
                client.execute(
                    "UPDATE ingredients SET quantity = ? WHERE id = ? AND user_id = ?",
                    [new_quantity, ingredient_id, user_id]
                )
    finally:
        client.close()


def use_ingredients(user_id, items):
    client = _connect()
    try:
        for name, quantity, unit in items:
            remaining = quantity
            rs = client.execute(
                """
                SELECT id, quantity
                FROM ingredients
                WHERE user_id = ?
                AND name = ?
                AND unit = ?
                ORDER BY (expiry_date = '') ASC, expiry_date ASC
                """,
                [user_id, name, unit]
            )

            for row in rs.rows:
                ingredient_id, current = row[0], row[1]
                if remaining <= 0:
                    break

                if current <= remaining:
                    client.execute(
                        "DELETE FROM ingredients WHERE id = ? AND user_id = ?",
                        [ingredient_id, user_id]
                    )
                    remaining = round(remaining - current, 4)
                else:
                    client.execute(
                        "UPDATE ingredients SET quantity = ? WHERE id = ? AND user_id = ?",
                        [round(current - remaining, 2), ingredient_id, user_id]
                    )
                    remaining = 0
    finally:
        client.close()


# ---------------------------------------------------------------
# レシピ・評価
# ---------------------------------------------------------------

def add_recipe(user_id, recipe_text):
    client = _connect()
    try:
        rs = client.execute(
            """
            INSERT INTO recipes (user_id, recipe_text, created_at)
            VALUES (?, ?, datetime('now', '+9 hours'))
            """,
            [user_id, recipe_text]
        )
        return rs.last_insert_rowid
    finally:
        client.close()


def add_feedback(user_id, recipe_id, rating):
    client = _connect()
    try:
        rs = client.execute(
            """
            INSERT INTO recipe_feedback
            (recipe_id, rating, created_at)
            SELECT id, ?, datetime('now', '+9 hours')
            FROM recipes
            WHERE id = ?
            AND user_id = ?
            """,
            [rating, recipe_id, user_id]
        )
        return rs.rows_affected > 0
    finally:
        client.close()


def get_recipe_feedback(user_id):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT r.recipe_text, rf.rating
            FROM recipes r
            JOIN recipe_feedback rf
                ON rf.recipe_id = r.id
            WHERE r.user_id = ?
            AND rf.id = (
                SELECT rf2.id
                FROM recipe_feedback rf2
                WHERE rf2.recipe_id = r.id
                ORDER BY rf2.created_at DESC, rf2.id DESC
                LIMIT 1
            )
            ORDER BY rf.created_at DESC
            """,
            [user_id]
        )
        return [tuple(row) for row in rs.rows]
    finally:
        client.close()


def get_recipe_history(user_id):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT
                r.id,
                r.recipe_text,
                r.created_at,
                (
                    SELECT rf.rating
                    FROM recipe_feedback rf
                    WHERE rf.recipe_id = r.id
                    ORDER BY rf.created_at DESC, rf.id DESC
                    LIMIT 1
                ) AS rating
            FROM recipes r
            WHERE r.user_id = ?
            ORDER BY r.id DESC
            """,
            [user_id]
        )
        return [tuple(row) for row in rs.rows]
    finally:
        client.close()


def get_recipe_by_id(user_id, recipe_id):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT
                r.id,
                r.recipe_text,
                r.created_at,
                (
                    SELECT rf.rating
                    FROM recipe_feedback rf
                    WHERE rf.recipe_id = r.id
                    ORDER BY rf.created_at DESC, rf.id DESC
                    LIMIT 1
                ) AS rating
            FROM recipes r
            WHERE r.id = ?
            AND r.user_id = ?
            """,
            [recipe_id, user_id]
        )
        return tuple(rs.rows[0]) if rs.rows else None
    finally:
        client.close()


def delete_recipe(user_id, recipe_id):
    client = _connect()
    try:
        client.execute(
            """
            DELETE FROM recipe_feedback
            WHERE recipe_id = ?
            AND EXISTS (
                SELECT 1
                FROM recipes
                WHERE recipes.id = recipe_feedback.recipe_id
                AND recipes.user_id = ?
            )
            """,
            [recipe_id, user_id]
        )
        client.execute(
            "DELETE FROM recipes WHERE id = ? AND user_id = ?",
            [recipe_id, user_id]
        )
    finally:
        client.close()


def parse_recipe(recipe_text):
    text = (recipe_text or "").strip()
    lines = text.splitlines()

    for i, line in enumerate(lines):
        m = re.match(r"^[\s#*>\-]*料理名[\s*]*[：:][\s*]*(.*)$", line)
        if m:
            title = m.group(1).strip(" *#_")
            if title:
                body = "\n".join(lines[:i] + lines[i + 1:]).strip()
                return title, body

    first = next((line for line in lines if line.strip()), "")
    title = first.strip(" *#_") or "レシピ"

    if len(title) > 40:
        title = title[:40] + "…"

    return title, text


def get_recipe_titles(user_id, limit=100):
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT recipe_text
            FROM recipes
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            [user_id]
        )
        rows = [tuple(row) for row in rs.rows]
    finally:
        client.close()

    titles = []
    seen = set()

    for (recipe_text,) in rows:
        if not (recipe_text or "").strip():
            continue

        title, _ = parse_recipe(recipe_text)
        if title in seen:
            continue

        seen.add(title)
        titles.append(title)

        if len(titles) >= limit:
            break

    return titles


# ---------------------------------------------------------------
# 買い物リスト
# ---------------------------------------------------------------

def get_shopping_list():
    client = _connect()
    try:
        rs = client.execute(
            """
            SELECT id, name, quantity, is_checked, created_at
            FROM shopping_list
            ORDER BY is_checked ASC, id DESC
            """
        )
        return [tuple(row) for row in rs.rows]
    finally:
        client.close()


def add_shopping_item(name, quantity=""):
    client = _connect()
    try:
        client.execute(
            """
            INSERT INTO shopping_list (name, quantity, created_at)
            VALUES (?, ?, datetime('now', '+9 hours'))
            """,
            [name, quantity]
        )
    finally:
        client.close()


def toggle_shopping_item(item_id):
    client = _connect()
    try:
        client.execute(
            """
            UPDATE shopping_list
            SET is_checked = CASE WHEN is_checked = 1 THEN 0 ELSE 1 END
            WHERE id = ?
            """,
            [item_id]
        )
    finally:
        client.close()


def delete_shopping_item(item_id):
    client = _connect()
    try:
        client.execute(
            "DELETE FROM shopping_list WHERE id = ?",
            [item_id]
        )
    finally:
        client.close()


def clear_completed_shopping_items():
    client = _connect()
    try:
        client.execute("DELETE FROM shopping_list WHERE is_checked = 1")
    finally:
        client.close()


def create_tables():
    init_db()
    print("Tursoにテーブルを作成しました")


if __name__ == "__main__":
    create_tables()