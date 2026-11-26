import string
import random
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import redis

app = Flask(__name__)
app.config['SECRET_KEY'] = 'super-secret-key-change-me'

# Підключення до MySQL
app.config['SQLALCHEMY_DATABASE_URI'] = 'mysql+pymysql://root:1234@localhost/url_shortener'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)

# Підключення до Redis (Memurai)
cache = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)

# Налаштування авторизації
login_manager = LoginManager(app)
login_manager.login_view = 'login'


# --- МОДЕЛІ БАЗИ ДАНИХ (MySQL) ---

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    links = db.relationship('Link', backref='owner', lazy=True)


class Link(db.Model):
    __tablename__ = 'links'
    id = db.Column(db.Integer, primary_key=True)
    original_url = db.Column(db.Text, nullable=False)
    short_code = db.Column(db.String(10), unique=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def generate_short_code(length=6):
    chars = string.ascii_letters + string.digits
    while True:
        code = ''.join(random.choices(chars, k=length))
        if not Link.query.filter_by(short_code=code).first():
            return code


# --- МАРШРУТИ (ROUTES) ---

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username').strip()
        password = request.form.get('password')

        if User.query.filter_by(username=username).first():
            flash('Користувач з таким логіном вже існує')
            return redirect(url_for('register'))

        new_user = User(
            username=username,
            password_hash=generate_password_hash(password)
        )
        db.session.add(new_user)
        db.session.commit()
        flash('Реєстрація успішна! Тепер увійдіть.')
        return redirect(url_for('login'))

    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username').strip()
        password = request.form.get('password')
        user = User.query.filter_by(username=username).first()

        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            return redirect(url_for('index'))
        flash('Невірний логін або пароль')

    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


@app.route('/', methods=['GET', 'POST'])
@login_required
def index():
    if request.method == 'POST':
        original_url = request.form.get('original_url').strip()
        if not original_url.startswith(('http://', 'https://')):
            original_url = 'https://' + original_url

        short_code = generate_short_code()
        new_link = Link(original_url=original_url, short_code=short_code, user_id=current_user.id)
        db.session.add(new_link)
        db.session.commit()

        # Кешуємо нове посилання в Redis (на 24 години) та ініціалізуємо лічильник кліків
        cache.set(f'url:{short_code}', original_url, ex=86400)
        cache.set(f'clicks:{short_code}', 0)

        return redirect(url_for('index'))

    user_links = Link.query.filter_by(user_id=current_user.id).order_by(Link.created_at.desc()).all()
    
    links_data = []
    for link in user_links:
        clicks = cache.get(f'clicks:{link.short_code}') or 0
        links_data.append({
            'id': link.id,
            'original_url': link.original_url,
            'short_code': link.short_code,
            'clicks': clicks
        })

    return render_template('index.html', links=links_data)


@app.route('/delete/<int:link_id>', methods=['POST'])
@login_required
def delete_link(link_id):
    link = Link.query.filter_by(id=link_id, user_id=current_user.id).first_or_404()
    
    cache.delete(f'url:{link.short_code}')
    cache.delete(f'clicks:{link.short_code}')
    
    db.session.delete(link)
    db.session.commit()
    return redirect(url_for('index'))


@app.route('/<short_code>')
def redirect_to_url(short_code):
    # 1. Швидкий пошук у Redis
    cached_url = cache.get(f'url:{short_code}')
    if cached_url:
        cache.incr(f'clicks:{short_code}')
        return redirect(cached_url)

    # 2. Якщо в кеші немає — беремо з MySQL та оновлюємо Redis
    link = Link.query.filter_by(short_code=short_code).first_or_404()
    cache.set(f'url:{short_code}', link.original_url, ex=86400)
    cache.incr(f'clicks:{short_code}')
    return redirect(link.original_url)


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True)