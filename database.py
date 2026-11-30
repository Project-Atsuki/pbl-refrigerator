
import os
import re
import sqlite3
from werkzeug.security import generate_password_hash, check_password_hash

# データベースファイルは database.py と同じフォルダに作る
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PBL.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS recipes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    recipe_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS recipe_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_id INTEGER NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    created_at TEXT NOT NULL,
    FOREIGN KEY (recipe_id) REFERENCES recipes(id)
);

CREATE TABLE IF NOT EXISTS shopping_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    quantity TEXT DEFAULT '',
    is_checked INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
"""

_initialized = False


def init_db():
    global _initialized

    conn = sqlite3.connect(DB_PATH)

    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()

    _initialized = True


def _connect():
    if not _initialized or not os.path.exists(DB_PATH):
        init_db()

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ---------------------------------------------------------------
# ユーザー・アカウント
# ---------------------------------------------------------------

def create_user(user_id, password):
    conn = _connect()
    cursor = conn.cursor()

    try:
        password_hash = generate_password_hash(password)

        cursor.execute("""
            INSERT INTO users (user_id, password_hash)
            VALUES (?, ?)
        """, (user_id, password_hash))

        conn.commit()
        return True

    except sqlite3.IntegrityError:
        return False

    finally:
        conn.close()


def verify_user(user_id, password):
    conn = _connect()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT password_hash
            FROM users
            WHERE user_id = ?
        """, (user_id,))

        result = cursor.fetchone()

        if result is None:
            return False

        return check_password_hash(result[0], password)

    finally:
        conn.close()


# ---------------------------------------------------------------
# 食材
# ---------------------------------------------------------------

def get_ingredients(user_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT id, name, quantity, unit, expiry_date
        FROM ingredients
        WHERE user_id = ?
    """, (user_id,))

    result = cursor.fetchall()
    conn.close()
    return result


def add_ingredient(user_id, name, quantity, unit, expiry_date):
    conn = _connect()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT id, quantity
            FROM ingredients
            WHERE user_id = ?
            AND name = ?
            AND expiry_date = ?
            AND unit = ?
        """, (user_id, name, expiry_date, unit))

        existing = cursor.fetchone()

        if existing:
            cursor.execute("""
                UPDATE ingredients
                SET quantity = ?
                WHERE id = ?
                AND user_id = ?
            """, (existing[1] + quantity, existing[0], user_id))
        else:
            cursor.execute("""
                INSERT INTO ingredients
                (user_id, name, quantity, unit, expiry_date)
                VALUES (?, ?, ?, ?, ?)
            """, (user_id, name, quantity, unit, expiry_date))

        conn.commit()

    finally:
        conn.close()


def delete_ingredient(user_id, ingredient_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        DELETE FROM ingredients
        WHERE id = ?
        AND user_id = ?
    """, (ingredient_id, user_id))

    conn.commit()
    conn.close()


def update_ingredient_quantity(user_id, ingredient_id, new_quantity):
    conn = _connect()
    cursor = conn.cursor()

    if new_quantity <= 0:
        cursor.execute("""
            DELETE FROM ingredients
            WHERE id = ?
            AND user_id = ?
        """, (ingredient_id, user_id))
    else:
        cursor.execute("""
            UPDATE ingredients
            SET quantity = ?
            WHERE id = ?
            AND user_id = ?
        """, (new_quantity, ingredient_id, user_id))

    conn.commit()
    conn.close()


def increase_ingredient(user_id, ingredient_id, amount):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE ingredients
        SET quantity = quantity + ?
        WHERE id = ?
        AND user_id = ?
    """, (amount, ingredient_id, user_id))

    conn.commit()
    conn.close()


def consume_ingredient(user_id, ingredient_id, amount=1):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT quantity
        FROM ingredients
        WHERE id = ?
        AND user_id = ?
    """, (ingredient_id, user_id))

    result = cursor.fetchone()

    if result:
        new_quantity = round(result[0] - amount, 2)

        if new_quantity <= 0:
            cursor.execute("""
                DELETE FROM ingredients
                WHERE id = ?
                AND user_id = ?
            """, (ingredient_id, user_id))
        else:
            cursor.execute("""
                UPDATE ingredients
                SET quantity = ?
                WHERE id = ?
                AND user_id = ?
            """, (new_quantity, ingredient_id, user_id))

    conn.commit()
    conn.close()


def use_ingredients(user_id, items):
    conn = _connect()
    cursor = conn.cursor()

    try:
        for name, quantity, unit in items:
            remaining = quantity

            cursor.execute("""
                SELECT id, quantity
                FROM ingredients
                WHERE user_id = ?
                AND name = ?
                AND unit = ?
                ORDER BY (expiry_date = '') ASC, expiry_date ASC
            """, (user_id, name, unit))

            for ingredient_id, current in cursor.fetchall():
                if remaining <= 0:
                    break

                if current <= remaining:
                    cursor.execute("""
                        DELETE FROM ingredients
                        WHERE id = ?
                        AND user_id = ?
                    """, (ingredient_id, user_id))

                    remaining = round(remaining - current, 4)

                else:
                    cursor.execute("""
                        UPDATE ingredients
                        SET quantity = ?
                        WHERE id = ?
                        AND user_id = ?
                    """, (round(current - remaining, 2), ingredient_id, user_id))

                    remaining = 0

        conn.commit()

    finally:
        conn.close()


# ---------------------------------------------------------------
# レシピ・評価
# ---------------------------------------------------------------

def add_recipe(user_id, recipe_text):
    conn = _connect()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO recipes (user_id, recipe_text, created_at)
            VALUES (?, ?, datetime('now', 'localtime'))
        """, (user_id, recipe_text))

        recipe_id = cursor.lastrowid
        conn.commit()
        return recipe_id

    finally:
        conn.close()


def add_feedback(user_id, recipe_id, rating):
    conn = _connect()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO recipe_feedback
            (recipe_id, rating, created_at)
            SELECT id, ?, datetime('now', 'localtime')
            FROM recipes
            WHERE id = ?
            AND user_id = ?
        """, (rating, recipe_id, user_id))

        conn.commit()
        return cursor.rowcount > 0

    finally:
        conn.close()


def get_recipe_feedback(user_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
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
    """, (user_id,))

    result = cursor.fetchall()
    conn.close()
    return result


def get_recipe_history(user_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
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
    """, (user_id,))

    result = cursor.fetchall()
    conn.close()
    return result


def get_recipe_by_id(user_id, recipe_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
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
    """, (recipe_id, user_id))

    result = cursor.fetchone()
    conn.close()
    return result


def delete_recipe(user_id, recipe_id):
    conn = _connect()
    cursor = conn.cursor()

    try:
        # 自分のレシピに紐づく評価だけ削除
        cursor.execute("""
            DELETE FROM recipe_feedback
            WHERE recipe_id = ?
            AND EXISTS (
                SELECT 1
                FROM recipes
                WHERE recipes.id = recipe_feedback.recipe_id
                AND recipes.user_id = ?
            )
        """, (recipe_id, user_id))

        # 自分のレシピだけ削除
        cursor.execute("""
            DELETE FROM recipes
            WHERE id = ?
            AND user_id = ?
        """, (recipe_id, user_id))

        conn.commit()

    finally:
        conn.close()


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
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT recipe_text
        FROM recipes
        WHERE user_id = ?
        ORDER BY id DESC
    """, (user_id,))

    rows = cursor.fetchall()
    conn.close()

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
# 買い物リスト（今回はユーザー別分離の対象外）
# ---------------------------------------------------------------

def get_shopping_list():
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT id, name, quantity, is_checked, created_at
        FROM shopping_list
        ORDER BY is_checked ASC, id DESC
    """)

    result = cursor.fetchall()
    conn.close()
    return result


def add_shopping_item(name, quantity=""):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO shopping_list (name, quantity, created_at)
        VALUES (?, ?, datetime('now', 'localtime'))
    """, (name, quantity))

    conn.commit()
    conn.close()


def toggle_shopping_item(item_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE shopping_list
        SET is_checked = CASE WHEN is_checked = 1 THEN 0 ELSE 1 END
        WHERE id = ?
    """, (item_id,))

    conn.commit()
    conn.close()


def delete_shopping_item(item_id):
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        DELETE FROM shopping_list
        WHERE id = ?
    """, (item_id,))

    conn.commit()
    conn.close()


def clear_completed_shopping_items():
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        DELETE FROM shopping_list
        WHERE is_checked = 1
    """)

    conn.commit()
    conn.close()


def create_tables():
    init_db()
    print("テーブルを作成しました")


if __name__ == "__main__":
    create_tables()
