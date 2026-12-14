
import json
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, jsonify, flash, session
)

from gemini import (
    get_recipe_suggestions,
    get_recipe_detail,
    extract_ingredients_from_image,
    chat_with_character,
    CHARACTER,
    PERSONAS,
    mask_secrets,
    classify_error,
    today_jst,
)

from database import (
    create_tables,
    create_user,
    verify_user,
    get_ingredients,
    add_ingredient,
    delete_ingredient,
    update_ingredient_quantity,
    consume_ingredient,
    increase_ingredient,
    use_ingredients,
    add_recipe,
    add_feedback,
    get_recipe_feedback,
    get_recipe_history,
    get_recipe_by_id,
    get_recipe_titles,
    delete_recipe,
    parse_recipe,
)


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key")


# ---------------------------------------------------------------
# ログイン確認
# ---------------------------------------------------------------

def login_required():
    """ログインしていなければログイン画面へ移動する。"""
    if "user_id" not in session:
        return redirect(url_for("login"))
    return None


# ---------------------------------------------------------------
# ユーザーのAPIキー（サーバーには保存しない）
#   ・フォーム送信（/upload）   : request.form["api_key"]
#   ・fetch（JSON）            : ヘッダー X-User-Api-Key
#   どちらも「そのリクエストの処理中だけ」使い、保存もログ出力もしない。
# ---------------------------------------------------------------

API_KEY_HEADER = "X-User-Api-Key"

# 印字可能なASCIIのみ・空白なし・20〜300文字（ヘッダーに載せられる文字だけ許可）
_API_KEY_RE = re.compile(r"[\x21-\x7E]{20,300}")


def get_request_api_key(from_form=False):
    """リクエストからAPIキーを取り出す。無い・形式が不正なら空文字を返す。"""
    if from_form:
        raw = request.form.get("api_key")
    else:
        raw = request.headers.get(API_KEY_HEADER)

    key = (raw or "").strip()

    return key if _API_KEY_RE.fullmatch(key) else ""


ERROR_MESSAGES = {
    "missing_api_key": "APIキーが設定されていません。トップ画面でキーを入力してください。",
    "invalid_api_key": "APIキーが無効のようです。トップ画面の「🔑 APIキーの設定」から入力し直してください。",
    "quota": "APIの利用上限に達したようです。しばらく待ってからもう一度お試しください。",
}


def error_message(code, default):
    return ERROR_MESSAGES.get(code, default)


def error_status(code):
    return {"missing_api_key": 400, "invalid_api_key": 400, "quota": 429}.get(code, 502)


def log_error(label, e, api_key):
    """エラーをログに出す。APIキーが含まれていても伏せ字にする。"""
    print(f"\n[!!! エラー発生 !!!] {label}: {mask_secrets(e, api_key)}\n")


def normalize_persona(value):
    """知らないペルソナ名は default にする（プロンプトに任意の文字列を入れさせない）。"""
    value = str(value or "default").strip()
    return value if value in PERSONAS else "default"


def json_login_required():
    return jsonify(error="ログインしてください。", code="login_required"), 401


# ---------------------------------------------------------------
# スクロール位置の復元
# ---------------------------------------------------------------

SCROLL_RESTORE_SCRIPT = """
<script>
// pbl_scroll_restore
(function () {
  var KEY = "pbl_scroll_restore";

  document.addEventListener("submit", function () {
    try {
      sessionStorage.setItem(KEY, JSON.stringify({
        path: location.pathname,
        y: window.scrollY,
        t: Date.now()
      }));
    } catch (e) {}
  }, true);

  window.addEventListener("DOMContentLoaded", function () {
    var saved = null;

    try {
      saved = JSON.parse(sessionStorage.getItem(KEY));
      sessionStorage.removeItem(KEY);
    } catch (e) {}

    if (saved && saved.path === location.pathname && Date.now() - saved.t < 10000) {
      window.scrollTo(0, saved.y);
    }
  });
})();
</script>
"""


# ---------------------------------------------------------------
# 単位の自由入力
# ---------------------------------------------------------------

UNIT_CUSTOM_SCRIPT = """
<script>
// pbl_unit_custom
(function () {
  function setup() {
    var selects = document.querySelectorAll('select[name="unit"]');

    selects.forEach(function (select) {
      var form = select.form;

      if (!form || select.dataset.customReady) return;
      if (!form.querySelector('[name="name"]') || !form.querySelector('[name="quantity"]')) return;
      if (form.querySelector('[name="unit_custom"]')) return;

      select.dataset.customReady = "1";

      var option = document.createElement("option");
      option.value = "__custom__";
      option.textContent = "その他（自分で入力）";
      select.appendChild(option);

      var input = document.createElement("input");
      input.type = "text";
      input.name = "unit_custom";
      input.placeholder = "単位を入力（例：束、枚）";
      input.maxLength = 10;
      input.style.display = "none";
      input.style.width = "100%";
      input.style.boxSizing = "border-box";
      input.style.marginTop = "8px";
      input.className = select.className;

      var qty = form.querySelector('[name="quantity"]');
      var row = select.parentElement;

      if (row && row !== form && qty && row.contains(qty)) {
        row.insertAdjacentElement("afterend", input);
      } else {
        input.style.flexBasis = "100%";
        select.insertAdjacentElement("afterend", input);
      }

      function toggle() {
        var isCustom = select.value === "__custom__";
        input.style.display = isCustom ? "block" : "none";
        input.required = isCustom;
        if (isCustom) input.focus();
      }

      select.addEventListener("change", toggle);
      toggle();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup);
  } else {
    setup();
  }
})();
</script>
"""


@app.after_request
def keep_scroll_position(response):
    if (
        response.status_code == 200
        and response.mimetype == "text/html"
        and not response.direct_passthrough
    ):
        html = response.get_data(as_text=True)
        if "</body>" in html:
            scripts = ""

            if "pbl_scroll_restore" not in html:
                scripts += SCROLL_RESTORE_SCRIPT

            if request.path == "/" and "pbl_unit_custom" not in html:
                scripts += UNIT_CUSTOM_SCRIPT

            if scripts:
                pos = html.rfind("</body>")
                html = html[:pos] + scripts + html[pos:]
                response.set_data(html)

    return response


create_tables()


# ---------------------------------------------------------------
# アカウント・ログイン
# ---------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        password = request.form.get("password", "")

        if not user_id or not password:
            flash("ユーザーIDとパスワードを入力してください。", "error")
            return redirect(url_for("register"))

        if len(user_id) < 3 or len(user_id) > 30:
            flash("ユーザーIDは3〜30文字にしてください。", "error")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("パスワードは8文字以上にしてください。", "error")
            return redirect(url_for("register"))

        if create_user(user_id, password):
            flash("アカウントを作成しました。ログインしてください。", "success")
            return redirect(url_for("login"))

        flash("そのユーザーIDはすでに使用されています。", "error")
        return redirect(url_for("register"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        password = request.form.get("password", "")

        if verify_user(user_id, password):
            session.clear()
            session["user_id"] = user_id
            return redirect(url_for("index"))

        flash("ユーザーIDまたはパスワードが違います。", "error")
        return redirect(url_for("login"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("ログアウトしました。", "success")
    return redirect(url_for("login"))


# ---------------------------------------------------------------
# 共通設定
# ---------------------------------------------------------------

NOT_FOOD_MSG = "食品ではないようです。食材のラベルやレシートを撮影してください。"
UNREADABLE_MSG = "画像から食材情報を読み取れませんでした。明るい場所で、文字がはっきり写るように撮り直してください。"

CUSTOM_UNIT_VALUE = "__custom__"
MAX_UNIT_LEN = 10


def resolve_unit(form):
    unit = (form.get("unit") or "").strip()

    if unit == CUSTOM_UNIT_VALUE:
        unit = unicodedata.normalize(
            "NFKC",
            form.get("unit_custom") or ""
        ).strip()

    if not unit or len(unit) > MAX_UNIT_LEN:
        return None

    return unit


_VULGAR = {
    "½": " 1/2",
    "⅓": " 1/3",
    "⅔": " 2/3",
    "¼": " 1/4",
    "¾": " 3/4"
}


def parse_quantity(value):
    s = str(value or "")

    for k, v in _VULGAR.items():
        s = s.replace(k, v)

    s = unicodedata.normalize("NFKC", s).replace("⁄", "/").strip()

    if not s:
        return None

    try:
        num = float(s)
    except ValueError:
        m = re.fullmatch(
            r"(?:(\d+)\s*(?:と|\+|\s)\s*)?(\d+)\s*/\s*(\d+)",
            s
        )

        if not m or int(m.group(3)) == 0:
            return None

        num = int(m.group(1) or 0) + int(m.group(2)) / int(m.group(3))

    num = round(num, 2)
    return num if num > 0 else None


def normalize_expiry(value):
    value = (value or "").strip().replace("/", "-").replace(".", "-")

    if not value:
        return None

    today = today_jst()

    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        pass

    try:
        d = datetime.strptime(
            f"{today.year}-{value}",
            "%Y-%m-%d"
        ).date()

        if d < today - timedelta(days=180):
            d = d.replace(year=today.year + 1)

        return d

    except ValueError:
        return None


def parse_gemini_result(result_text):
    clean = re.sub(r"```json\s*", "", result_text, flags=re.IGNORECASE)
    clean = re.sub(r"```\s*", "", clean).strip()
    data = json.loads(clean)

    if isinstance(data, list):
        return "ok", "", data

    return (
        data.get("status", "ok"),
        data.get("reason", ""),
        data.get("items", [])
    )


# ---------------------------------------------------------------
# メイン画面・食材管理
# ---------------------------------------------------------------

@app.route("/", methods=["GET", "POST"])
def index():
    check = login_required()
    if check:
        return check

    user_id = session["user_id"]

    if request.method == "POST":
        name = request.form["name"]
        quantity = int(request.form["quantity"])
        unit = resolve_unit(request.form)
        expiry_date = request.form["expiry_date"]

        if unit is None:
            flash(f"単位を{MAX_UNIT_LEN}文字以内で入力してください。", "error")
            return redirect(url_for("index"))

        add_ingredient(
            user_id,
            name,
            quantity,
            unit,
            expiry_date
        )

        return redirect(url_for("index"))

    ingredients = get_ingredients(user_id)

    return render_template(
        "index.html",
        ingredients=ingredients,
        user_id=user_id
    )


MAX_UPLOAD_IMAGES = 10               # 1回で読み取れる最大枚数
MAX_IMAGE_BYTES = 10 * 1024 * 1024   # 1枚あたりの上限（10MB）
UPLOAD_WORKERS = 4                   # 同時にGeminiへ問い合わせる数


@app.route("/upload", methods=["POST"])
def upload():
    check = login_required()
    if check:
        return check

    api_key = get_request_api_key(from_form=True)

    if not api_key:
        flash(ERROR_MESSAGES["missing_api_key"], "error")
        return redirect(url_for("index"))

    # 複数枚に対応（フィールド名は従来どおり "image"）
    files = [f for f in request.files.getlist("image") if f and f.filename]

    if not files:
        flash("画像が選択されていません。ファイルを選んでください。", "error")
        return redirect(url_for("index"))

    notes = []

    if len(files) > MAX_UPLOAD_IMAGES:
        notes.append(
            f"一度に読み取れるのは{MAX_UPLOAD_IMAGES}枚までのため、"
            f"先頭の{MAX_UPLOAD_IMAGES}枚だけ処理しました。"
        )
        files = files[:MAX_UPLOAD_IMAGES]

    # 画像でないファイル・大きすぎるファイルは除く
    valid = []
    skipped = 0

    for f in files:
        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)

        if not (f.mimetype or "").startswith("image/") or size > MAX_IMAGE_BYTES:
            skipped += 1
            continue

        valid.append(f)

    if skipped:
        notes.append(
            f"{skipped}枚は画像ではない、またはサイズが大きすぎるため除きました。"
        )

    if not valid:
        flash("読み取れる画像がありません。10MB以下の画像を選んでください。", "error")
        return redirect(url_for("index"))

    # ファイルはリクエストスレッドで読み込んでから並列に処理する
    # （アップロードされたファイルは別スレッドから読まない）
    payloads = [(f.read(), f.mimetype) for f in valid]

    def work(payload):
        image_bytes, mime = payload
        result_text = extract_ingredients_from_image(
            image_bytes, mime, api_key=api_key
        )
        return parse_gemini_result(result_text)

    results = []   # 各画像の (status, reason, items) または Exception

    with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
        futures = [pool.submit(work, p) for p in payloads]

        for fut in futures:
            try:
                results.append(fut.result())
            except Exception as e:
                results.append(e)

    # APIキーの問題・利用上限は、全画像に共通なので最初の1件で中止して案内する
    for r in results:
        if isinstance(r, Exception):
            code = classify_error(r)

            if code in ("missing_api_key", "invalid_api_key", "quota"):
                log_error("画像の読み取りでエラー", r, api_key)
                flash(error_message(code, ""), "error")
                return redirect(url_for("index"))

    items = []
    not_food = 0
    unreadable = 0
    failed = 0

    for r in results:
        if isinstance(r, Exception):
            log_error("画像の読み取りでエラー", r, api_key)
            failed += 1
            continue

        status, _reason, found = r

        if status == "not_food":
            not_food += 1
        elif status == "unreadable" or not found:
            unreadable += 1
        else:
            items.extend(found)

    today = today_jst()
    registered = []
    user_id = session["user_id"]

    for item in items:
        name = (item.get("name") or "").strip() or "名称不明"

        try:
            qty = int(item.get("quantity", 1))
        except (ValueError, TypeError):
            qty = 1

        expiry = normalize_expiry(item.get("expiry_date"))

        if expiry is not None and expiry < today:
            continue

        try:
            add_ingredient(
                user_id,
                name,
                qty,
                item.get("unit") or "個",
                expiry.isoformat() if expiry else ""
            )

            if name not in registered:
                registered.append(name)

        except Exception:
            pass

    total = len(valid)

    if registered:
        flash(
            f"読み取り成功（{total}枚）：{'、'.join(registered)} を登録しました。",
            "success"
        )

        problems = []
        if not_food:
            problems.append(f"食品ではない画像 {not_food}枚")
        if unreadable:
            problems.append(f"読み取れなかった画像 {unreadable}枚")
        if failed:
            problems.append(f"エラーになった画像 {failed}枚")

        if problems:
            flash("、".join(problems) + "は登録していません。", "warning")

    else:
        # 1枚も登録できなかった場合は、原因をまとめて伝える
        if failed and not (not_food or unreadable):
            flash("読み取りに失敗しました。時間をおいてもう一度お試しください。", "error")
        elif total == 1 and not_food:
            flash(NOT_FOOD_MSG, "error")
        elif not_food and not unreadable and not failed:
            flash(NOT_FOOD_MSG, "error")
        else:
            flash(UNREADABLE_MSG, "error")

    for n in notes:
        flash(n, "warning")

    return redirect(url_for("index"))


@app.route("/delete/<int:ingredient_id>", methods=["POST"])
def delete(ingredient_id):
    check = login_required()
    if check:
        return check

    user_id = session["user_id"]
    quantity_to_delete = request.form.get("quantity")

    if quantity_to_delete:
        qty = parse_quantity(quantity_to_delete)

        if qty is not None:
            consume_ingredient(user_id, ingredient_id, qty)
    else:
        delete_ingredient(user_id, ingredient_id)

    return redirect(url_for("index"))


@app.route("/add_quantity/<int:ingredient_id>", methods=["POST"])
def add_quantity(ingredient_id):
    check = login_required()
    if check:
        return check

    qty = parse_quantity(request.form.get("quantity"))

    if qty is None:
        flash("追加する数量を正しく入力してください。", "error")
    else:
        increase_ingredient(
            session["user_id"],
            ingredient_id,
            qty
        )

    return redirect(url_for("index"))


@app.route("/update/<int:ingredient_id>", methods=["POST"])
def update(ingredient_id):
    check = login_required()
    if check:
        return check

    quantity = int(request.form["quantity"])

    update_ingredient_quantity(
        session["user_id"],
        ingredient_id,
        quantity
    )

    return redirect(url_for("index"))


@app.route("/use", methods=["POST"])
def use():
    check = login_required()
    if check:
        return check

    names = request.form.getlist("name")
    quantities = request.form.getlist("quantity")
    units = request.form.getlist("unit")

    items = []

    for name, q, unit in zip(names, quantities, units):
        qty = parse_quantity(q)

        if qty is None:
            continue

        items.append((
            name,
            int(qty) if float(qty).is_integer() else qty,
            unit
        ))

    use_ingredients(session["user_id"], items)

    if request.headers.get("X-Requested-With") == "fetch":
        return "", 204

    return redirect(url_for("index"))


# ---------------------------------------------------------------
# レシピ提案
# ---------------------------------------------------------------

@app.route("/recipe")
def recipe():
    """
    画面だけを返す。APIキーはブラウザの sessionStorage にあるため、
    料理名の提案は画面側から /recipe/suggestions を呼んで取得する。
    """
    check = login_required()
    if check:
        return check

    persona = normalize_persona(request.args.get("persona"))

    return render_template(
        "recipe.html",
        no_ingredients=not get_ingredients(session["user_id"]),
        current_persona=persona
    )


@app.route("/recipe/suggestions", methods=["POST"])
def recipe_suggestions():
    if "user_id" not in session:
        return json_login_required()

    api_key = get_request_api_key()

    if not api_key:
        return jsonify(
            error=ERROR_MESSAGES["missing_api_key"],
            code="missing_api_key"
        ), 400

    data = request.get_json(silent=True) or {}
    persona = normalize_persona(data.get("persona"))
    user_id = session["user_id"]

    ingredients = get_ingredients(user_id)

    if not ingredients:
        return jsonify(
            error="冷蔵庫に食材が登録されていません。",
            code="no_ingredients"
        ), 400

    feedback = [
        (parse_recipe(text)[0], rating)
        for text, rating in get_recipe_feedback(user_id)
    ]

    past_titles = get_recipe_titles(user_id)

    try:
        suggestions = get_recipe_suggestions(
            ingredients,
            feedback,
            past_titles,
            persona=persona,
            api_key=api_key
        )

    except Exception as e:
        log_error("料理名の生成でエラー", e, api_key)
        code = classify_error(e)
        return jsonify(
            error=error_message(
                code,
                "料理名の提案に失敗しました。もう一度お試しください。"
            ),
            code=code
        ), error_status(code)

    return jsonify(suggestions=suggestions)


@app.route("/recipe/detail", methods=["POST"])
def recipe_detail():
    if "user_id" not in session:
        return json_login_required()

    api_key = get_request_api_key()

    if not api_key:
        return jsonify(
            error=ERROR_MESSAGES["missing_api_key"],
            code="missing_api_key"
        ), 400

    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    persona = normalize_persona(data.get("persona"))

    if not name or len(name) > 100:
        return jsonify(error="料理名が正しくありません。"), 400

    try:
        detail = get_recipe_detail(
            name,
            get_ingredients(session["user_id"]),
            persona=persona,
            api_key=api_key
        )

    except Exception as e:
        log_error("レシピ詳細の生成でエラー", e, api_key)
        code = classify_error(e)
        return jsonify(
            error=error_message(code, "レシピの取得に失敗しました。"),
            code=code
        ), error_status(code)

    recipe_text = f"料理名：{name}\n{detail}"

    return jsonify(
        detail=detail,
        recipe_text=recipe_text
    )


@app.route("/save_recipe", methods=["POST"])
def save_recipe():
    check = login_required()
    if check:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(error="ログインしてください。"), 401
        return check

    recipe_text = request.form.get("recipe_text", "").strip()

    if not recipe_text:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(error="レシピが空です。"), 400

        return redirect(url_for("index"))

    recipe_id = add_recipe(
        session["user_id"],
        recipe_text
    )

    history_url = url_for(
        "history",
        _anchor=f"recipe-{recipe_id}"
    )

    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(id=recipe_id, url=history_url)

    return redirect(history_url)


# ---------------------------------------------------------------
# レシピ評価
# ---------------------------------------------------------------

@app.route("/feedback/<int:recipe_id>", methods=["POST"])
def feedback(recipe_id):
    check = login_required()
    if check:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(error="ログインしてください。"), 401
        return check

    user_id = session["user_id"]
    rating = request.form.get("rating", type=int)
    is_fetch = request.headers.get("X-Requested-With") == "fetch"

    if (
        rating not in (1, 2, 3, 4, 5)
        or get_recipe_by_id(user_id, recipe_id) is None
    ):
        if is_fetch:
            return jsonify(error="評価を保存できませんでした。"), 400

        return redirect(url_for("history"))

    if not add_feedback(user_id, recipe_id, rating):
        if is_fetch:
            return jsonify(error="評価を保存できませんでした。"), 400

        return redirect(url_for("history"))

    if is_fetch:
        return jsonify(ok=True, rating=rating)

    if request.form.get("next") == "detail":
        return redirect(
            url_for("history_detail", recipe_id=recipe_id)
        )

    return redirect(url_for(
        "history",
        ingredient=request.form.get("ingredient") or None,
        sort=request.form.get("sort") or None,
        _anchor=f"recipe-{recipe_id}"
    ))


# ---------------------------------------------------------------
# レシピ本文から食材名を抽出
# ---------------------------------------------------------------

def extract_ingredient_names(recipe_text):
    names = []
    in_section = False

    for line in (recipe_text or "").splitlines():
        s = line.strip().strip("*#> ")

        if re.match(r"^(【)?材料", s):
            in_section = True
            continue

        if in_section and re.match(r"^(【)?(作り方|手順)", s):
            break

        if not in_section:
            continue

        m = re.match(r"^[-*・•●]\s*(.+)$", line.strip())

        if not m:
            continue

        item = m.group(1).strip(" *")
        name = re.split(r"[：:\s　（(]", item, 1)[0].strip("* ")

        if name and name not in names:
            names.append(name)

    return names


def count_fridge_matches(ingredient_names, fridge_names):
    count = 0

    for ing in ingredient_names:
        if any(f in ing or ing in f for f in fridge_names):
            count += 1

    return count


# ---------------------------------------------------------------
# レシピ履歴
# ---------------------------------------------------------------

@app.route("/history")
def history():
    check = login_required()
    if check:
        return check

    user_id = session["user_id"]
    selected_ingredient = request.args.get("ingredient", "").strip()
    sort = request.args.get("sort", "new")

    fridge_names = {
        row[1] for row in get_ingredients(user_id)
    }

    recipes = []
    ingredient_counts = {}

    for recipe_id, recipe_text, created_at, rating in get_recipe_history(user_id):
        title, body = parse_recipe(recipe_text)
        names = extract_ingredient_names(recipe_text)

        for n in names:
            ingredient_counts[n] = ingredient_counts.get(n, 0) + 1

        recipes.append({
            "id": recipe_id,
            "title": title,
            "body": body,
            "created_at": created_at,
            "rating": rating,
            "ingredients": names,
            "fridge_match": count_fridge_matches(
                names,
                fridge_names
            ),
        })

    ingredient_options = sorted(
        ingredient_counts.items(),
        key=lambda kv: (-kv[1], kv[0])
    )

    if selected_ingredient:
        recipes = [
            r for r in recipes
            if any(
                selected_ingredient in n
                for n in r["ingredients"]
            )
        ]

    if sort == "rating":
        recipes.sort(
            key=lambda r: (
                r["rating"] is None,
                -(r["rating"] or 0),
                -r["id"]
            )
        )

    elif sort == "fridge":
        recipes.sort(
            key=lambda r: (
                -r["fridge_match"],
                -r["id"]
            )
        )

    else:
        sort = "new"
        recipes.sort(key=lambda r: -r["id"])

    return render_template(
        "history.html",
        recipes=recipes,
        ingredient_options=ingredient_options,
        selected_ingredient=selected_ingredient,
        sort=sort,
    )


@app.route("/delete_recipe/<int:recipe_id>", methods=["POST"])
def delete_recipe_route(recipe_id):
    check = login_required()
    if check:
        return check

    delete_recipe(
        session["user_id"],
        recipe_id
    )

    return redirect(url_for(
        "history",
        ingredient=request.form.get("ingredient") or None,
        sort=request.form.get("sort") or None
    ))


@app.route("/history/<int:recipe_id>")
def history_detail(recipe_id):
    check = login_required()
    if check:
        return check

    recipe = get_recipe_by_id(
        session["user_id"],
        recipe_id
    )

    if recipe is None:
        return "レシピが見つかりません", 404

    return render_template(
        "recipe.html",
        recipe=recipe[1],
        recipe_id=recipe[0],
        rating=recipe[3],
        history_view=True
    )


# ---------------------------------------------------------------
# キャラクターとのチャット
# ---------------------------------------------------------------

MAX_CHAT_MESSAGE_LEN = 500
MAX_CHAT_HISTORY = 20


def sanitize_chat_history(raw):
    cleaned = []

    if not isinstance(raw, list):
        return cleaned

    for turn in raw[-MAX_CHAT_HISTORY:]:
        if not isinstance(turn, dict):
            continue

        role = "user" if turn.get("role") == "user" else "model"
        text = str(
            turn.get("text", "")
        ).strip()[:MAX_CHAT_MESSAGE_LEN * 2]

        if text:
            cleaned.append({
                "role": role,
                "text": text
            })

    return cleaned


CHARACTER_IMAGE_EXTS = (
    "png", "webp", "jpg", "jpeg", "gif", "svg"
)


def find_character_images():
    folder = os.path.join(
        app.static_folder,
        "character"
    )

    try:
        listing = sorted(os.listdir(folder))
    except OSError:
        listing = []

    files = {
        name.lower(): name
        for name in listing
    }

    images = {}

    for expression in CHARACTER["expressions"]:
        url = url_for(
            "static",
            filename=f"character/{expression}.png"
        )

        for ext in CHARACTER_IMAGE_EXTS:
            real_name = files.get(
                f"{expression}.{ext}"
            )

            if real_name:
                mtime = int(
                    os.path.getmtime(
                        os.path.join(folder, real_name)
                    )
                )

                url = url_for(
                    "static",
                    filename=f"character/{real_name}",
                    v=mtime
                )

                break

        images[expression] = url

    return images, folder, listing


@app.route("/chat")
def chat_page():
    check = login_required()
    if check:
        return check

    images, image_folder, found_files = find_character_images()

    print(f"[chat] 画像フォルダ: {image_folder}")
    print(
        f"[chat] フォルダ内のファイル: "
        f"{found_files or '（フォルダが無い、または空です）'}"
    )

    return render_template(
        "chat.html",
        character=CHARACTER,
        images=images,
        image_folder=image_folder,
        found_files=found_files
    )


@app.route("/chat/message", methods=["POST"])
def chat_message():
    if "user_id" not in session:
        return json_login_required()

    api_key = get_request_api_key()

    if not api_key:
        return jsonify(
            error=ERROR_MESSAGES["missing_api_key"],
            code="missing_api_key"
        ), 400

    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()

    if not message:
        return jsonify(error="メッセージが空です。"), 400

    if len(message) > MAX_CHAT_MESSAGE_LEN:
        return jsonify(
            error=f"メッセージは{MAX_CHAT_MESSAGE_LEN}文字以内にしてください。"
        ), 400

    user_id = session["user_id"]
    history = sanitize_chat_history(data.get("history"))

    feedback = [
        (parse_recipe(text)[0], rating)
        for text, rating in get_recipe_feedback(user_id)
    ]

    try:
        result = chat_with_character(
            message,
            history,
            get_ingredients(user_id),
            feedback,
            get_recipe_titles(user_id),
            api_key=api_key
        )

    except Exception as e:
        log_error("チャットの生成でエラー", e, api_key)
        code = classify_error(e)
        return jsonify(
            error=error_message(
                code,
                "うまく返事できませんでした。もう一度お試しください。"
            ),
            code=code
        ), error_status(code)

    return jsonify(result)


if __name__ == "__main__":
    # Flaskのデバッグ画面はエラー時にローカル変数（APIキーを含む）を表示できるため、
    # 既定ではOFF。開発中だけ FLASK_DEBUG=1 を指定して使う。
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=os.environ.get("FLASK_DEBUG") == "1"
    )
