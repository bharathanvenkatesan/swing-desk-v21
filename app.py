import base64, hashlib, os, pathlib, secrets, time
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from cryptography.fernet import Fernet
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash as _gph

def generate_password_hash(p):  # pbkdf2 works on every Python build (macOS system Python lacks scrypt) and uses little memory
    return _gph(p, method="pbkdf2:sha256")
import brokers, technicals

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
SECRET = os.getenv("SECRET_KEY") or "dev-only-secret"
db_url = os.getenv("DATABASE_URL", "sqlite:///local.db").strip()
# Neon/Render give postgres:// or postgresql://. Name the psycopg2 driver explicitly, since requirements.txt installs psycopg2-binary.
for _old in ("postgres://", "postgresql://"):
    if db_url.startswith(_old): db_url = "postgresql+psycopg2://" + db_url[len(_old):]; break
app.config.update(SECRET_KEY=SECRET, SQLALCHEMY_DATABASE_URI=db_url, SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 280},
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=bool(os.getenv("RENDER")))
db = SQLAlchemy(app)
from datetime import timedelta
app.permanent_session_lifetime = timedelta(days=30)
fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest()))

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(200), unique=True, nullable=False)
    pw = db.Column(db.String(300), nullable=False)

class Cred(db.Model):  # every API key and broker token is stored encrypted
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True, nullable=False)
    name = db.Column(db.String(50), nullable=False)
    val = db.Column(db.Text, nullable=False)
    at = db.Column(db.Float, default=time.time)
    __table_args__ = (db.UniqueConstraint("user_id", "name"),)

with app.app_context():
    db.create_all()
    # Owner account from environment variables (set APP_EMAIL and APP_PASSWORD in Render). Changing the password variable changes the login.
    _ae, _ap = os.getenv("APP_EMAIL", "").strip().lower(), os.getenv("APP_PASSWORD", "")
    if _ae and len(_ap) >= 10:
        _o = User.query.filter_by(email=_ae).first()
        if not _o: _o = User(email=_ae, pw=""); db.session.add(_o)
        _o.pw = generate_password_hash(_ap); db.session.commit()
    # Emergency reset: set RESET_EMAIL and RESET_PASSWORD in Render, redeploy, log in, then delete both.
    _e, _p = os.getenv("RESET_EMAIL", "").strip().lower(), os.getenv("RESET_PASSWORD", "")
    if _e and len(_p) >= 10:
        _u = User.query.filter_by(email=_e).first()
        if _u:
            _u.pw = generate_password_hash(_p); db.session.commit()

FIELDS = [("upstox_client_id", "Upstox API key (client ID)"), ("upstox_client_secret", "Upstox API secret"),
          ("zerodha_api_key", "Zerodha Kite API key"), ("zerodha_api_secret", "Zerodha Kite API secret"),
          ("gemini_key", "Gemini API key (AI research)"), ("groq_key", "Groq API key (AI fallback)"),
          ("mtf_rate", "MTF interest rate, % per year (for the cost estimate)"), ("gemini_model", "Gemini model name (optional; default gemini-2.5-flash)"), ("groq_model", "Groq model name (optional; default openai/gpt-oss-20b)")]

def me():
    return db.session.get(User, session["uid"]) if session.get("uid") else None

def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if not me(): return redirect(url_for("login"))
        return f(*a, **k)
    return w

def get_cred(name, with_time=False):
    c = Cred.query.filter_by(user_id=session["uid"], name=name).first()
    if not c: return (None, None) if with_time else None
    v = fernet.decrypt(c.val.encode()).decode()
    return (v, c.at) if with_time else v

def set_cred(name, value):
    c = Cred.query.filter_by(user_id=session["uid"], name=name).first() or Cred(user_id=session["uid"], name=name, val="")
    c.val, c.at = fernet.encrypt(value.encode()).decode(), time.time()
    db.session.add(c); db.session.commit()

@app.before_request
def csrf_check():
    if request.method == "POST" and not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "x")):
        abort(400)

@app.context_processor
def inject():
    session.setdefault("csrf", secrets.token_hex(16))
    return {"csrf": session["csrf"], "user": me()}

@app.route("/register", methods=["GET", "POST"])
def register():
    if User.query.count() and os.getenv("ALLOW_SIGNUP") != "1":
        return "Sign-ups are closed. Ask the owner to enable ALLOW_SIGNUP.", 403
    if request.method == "POST":
        email, pw = request.form["email"].strip().lower(), request.form["password"]
        if len(pw) < 10 or "@" not in email: flash("Use a valid email and a password of at least 10 characters.")
        elif User.query.filter_by(email=email).first(): flash("That email is already registered.")
        else:
            u = User(email=email, pw=generate_password_hash(pw)); db.session.add(u); db.session.commit()
            session.clear(); session["uid"] = u.id; return redirect(url_for("home"))
    return render_template("login.html", mode="register")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = User.query.filter_by(email=request.form["email"].strip().lower()).first()
        if u and check_password_hash(u.pw, request.form["password"]):
            session.clear(); session.permanent = True; session["uid"] = u.id; return redirect(url_for("home"))
        time.sleep(1); flash("Wrong email or password.")
    return render_template("login.html", mode="login", first=User.query.count() == 0)

@app.post("/logout")
def logout():
    session.clear(); return redirect(url_for("login"))

@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        u = me()
        if not check_password_hash(u.pw, request.form["old"]): flash("Current password is wrong.")
        elif len(request.form["new"]) < 10: flash("New password must be at least 10 characters.")
        else:
            u.pw = generate_password_hash(request.form["new"]); db.session.commit(); flash("Password changed.")
    return render_template("account.html")

@app.get("/")
@login_required
def home():
    st = {}
    for k in ("upstox_token", "zerodha_token"):
        v, at = get_cred(k, True); st[k] = time.strftime("%d %b %H:%M", time.localtime(at)) if v else None
    return render_template("home.html", st=st)

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        for name, _ in FIELDS:
            if request.form.get(name, "").strip(): set_cred(name, request.form[name].strip())
        flash("Saved."); return redirect(url_for("settings"))
    return render_template("settings.html", fields=[(n, l, bool(get_cred(n))) for n, l in FIELDS],
                           up_cb=url_for("cb_upstox", _external=True), kite_cb=url_for("cb_zerodha", _external=True))

@app.get("/connect/upstox")
@login_required
def connect_upstox():
    cid = get_cred("upstox_client_id")
    if not cid or not get_cred("upstox_client_secret"):
        flash("Save your Upstox API key and secret first."); return redirect(url_for("settings"))
    session["ux_state"] = secrets.token_hex(8)
    return redirect(brokers.upstox_login_url(cid, url_for("cb_upstox", _external=True), session["ux_state"]))

@app.get("/callback/upstox")
@login_required
def cb_upstox():
    try:
        if request.args.get("state") != session.pop("ux_state", None) or not request.args.get("code"): raise brokers.BrokerError("Login was not completed.")
        set_cred("upstox_token", brokers.upstox_exchange(get_cred("upstox_client_id"), get_cred("upstox_client_secret"),
                                                         url_for("cb_upstox", _external=True), request.args["code"]))
        flash("Upstox connected.")
    except Exception as e: flash(f"Upstox connection failed: {str(e)[:200]}")
    return redirect(url_for("home"))

@app.get("/connect/zerodha")
@login_required
def connect_zerodha():
    if not get_cred("zerodha_api_key") or not get_cred("zerodha_api_secret"):
        flash("Save your Zerodha API key and secret first."); return redirect(url_for("settings"))
    return redirect(brokers.kite_login_url(get_cred("zerodha_api_key")))

@app.get("/callback/zerodha")
@login_required
def cb_zerodha():
    try:
        if request.args.get("status") != "success" or not request.args.get("request_token"): raise brokers.BrokerError("Login was not completed.")
        set_cred("zerodha_token", brokers.kite_exchange(get_cred("zerodha_api_key"), get_cred("zerodha_api_secret"), request.args["request_token"]))
        flash("Zerodha connected.")
    except Exception as e: flash(f"Zerodha connection failed: {str(e)[:200]}")
    return redirect(url_for("home"))

def seed_keys():
    """Reads my_keys.txt (this folder, or the folder above it) and saves the keys, so you never retype them after an update."""
    here = pathlib.Path(__file__).parent
    f = next((p for p in (here / "my_keys.txt", here.parent / "my_keys.txt") if p.exists()), None)
    if not f: return
    names = {n for n, _ in FIELDS}
    with app.app_context():
        u = User.query.first()
        if not u: u = User(email="local@local", pw=generate_password_hash("local-no-login")); db.session.add(u); db.session.commit()
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1); k, v = k.strip().lower(), v.strip().strip("\"'")
            if k in names and v:
                c = Cred.query.filter_by(user_id=u.id, name=k).first() or Cred(user_id=u.id, name=k, val="")
                c.val, c.at = fernet.encrypt(v.encode()).decode(), time.time(); db.session.add(c)
        db.session.commit()
seed_keys()

import v4
v4.init(app, db, login_required, get_cred, me, Cred, fernet)

if __name__ == "__main__":
    app.run(debug=True, port=5000)


@app.route("/keys/import", methods=["GET", "POST"])
@login_required
def keys_import():
    """Load API keys from a plain text file (lines like upstox_client_id=XXXX). Keys go into the encrypted store; the file is not kept."""
    if request.method == "POST":
        f = request.files.get("file"); text = f.read().decode("utf-8", "ignore") if f else (request.form.get("text") or "")
        names = {n for n, _ in FIELDS}; saved = []
        for line in text.splitlines():
            if "=" not in line or line.strip().startswith("#"): continue
            k, v = line.split("=", 1); k = k.strip().lower(); v = v.strip().strip('"').strip("'")
            if k in names and v: set_cred(k, v); saved.append(k)
        flash("Imported: " + (", ".join(saved) if saved else "nothing recognised. Check the names match the example file."))
        return redirect(url_for("settings"))
    return render_template("keys_import.html")
