import os
import socket
import sys
import traceback
import secrets
import jwt
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, jsonify, request, session, redirect, url_for
from config import config
from extensions import db, login_manager, limiter, cache, socketio
from models import Issue, User
from geoalchemy2.functions import ST_DWithin, ST_GeogFromText
from geoalchemy2 import Geography
from sqlalchemy import cast
from werkzeug.middleware.proxy_fix import ProxyFix
import math
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from data_exporter import exporter
from werkzeug.security import generate_password_hash, check_password_hash

def create_app(config_class=config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Initialize data exporter
    exporter.init_app(app)
    
    if not app.config.get('SQLALCHEMY_DATABASE_URI'):
        raise RuntimeError('DATABASE_URL must be set')
    if app.config.get('FLASK_ENV') == 'production':
        if not os.environ.get('SECRET_KEY') or len(os.environ['SECRET_KEY']) < 32:
            raise RuntimeError('Set a strong SECRET_KEY in the hosting environment')
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    app.config['MAX_CONTENT_LENGTH'] = 64 * 1024

    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)
    
    # Initialize limiter (for development, in-memory storage is automatic)
    limiter.init_app(app)
    
    cache.init_app(app)
    socketio.init_app(app, async_mode='threading')

    # JWT Secret for admin tokens
    JWT_SECRET = app.config['SECRET_KEY']

    # Admin token required decorator
    def admin_token_required(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            token = None
            
            # Get token from header
            if 'Authorization' in request.headers:
                auth_header = request.headers['Authorization']
                if auth_header.startswith('Bearer '):
                    token = auth_header.split(' ')[1]
            
            if not token:
                return jsonify({'error': 'Token is missing'}), 401
            
            try:
                data = jwt.decode(token, JWT_SECRET, algorithms=['HS256'])
                current_user = User.query.filter_by(id=data['user_id'], is_admin=True).first()
                if not current_user:
                    return jsonify({'error': 'Invalid token'}), 401
            except jwt.ExpiredSignatureError:
                return jsonify({'error': 'Token has expired'}), 401
            except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
                return jsonify({'error': 'Invalid token'}), 401
            
            return f(current_user, *args, **kwargs)
        return decorated

    # Register routes
    @app.route('/')
    def index():
        return render_template('index.html')

    # Admin login page
    @app.route('/admin/login')
    def admin_login():
        return render_template('admin_login.html')

    # Admin dashboard
    @app.route('/admin/dashboard')
    def admin_dashboard():
        return render_template('admin_dashboard.html')

    # Admin login: only database-backed accounts, no fallback credentials.
    @app.route('/api/admin/login', methods=['POST'])
    @limiter.limit("5/minute")
    def admin_login_api():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'error': 'Invalid request'}), 400
        email, password = data.get('email'), data.get('password')
        if not isinstance(email, str) or not isinstance(password, str) or not email or not password or len(email) > 120 or len(password) > 256:
            return jsonify({'error': 'Email and password required'}), 400
        try:
            user = User.query.filter_by(email=email.strip().lower(), is_admin=True).first()
            if not user or not user.check_password(password):
                return jsonify({'error': 'Invalid credentials'}), 401
            user.last_login = datetime.now()
            db.session.commit()
            token = jwt.encode({'user_id': user.id, 'email': user.email,
                'exp': datetime.now() + timedelta(hours=8)}, JWT_SECRET, algorithm='HS256')
            return jsonify({'success': True, 'token': token, 'username': user.username, 'user_id': user.id})
        except Exception:
            db.session.rollback()
            app.logger.exception("Admin login failed")
            return jsonify({'error': 'Login failed'}), 500

    # Resolve issue API (admin only)
    @app.route('/api/admin/issues/<int:issue_id>/resolve', methods=['POST'])
    @admin_token_required
    def resolve_issue(current_user, issue_id):
        try:
            issue = Issue.query.get(issue_id)
            
            if not issue:
                return jsonify({'error': 'Issue not found'}), 404
            
            if issue.status == 'resolved':
                return jsonify({'error': 'Issue already resolved'}), 400
            
            # Update issue
            issue.status = 'resolved'
            issue.resolved_by = current_user.id
            issue.resolved_at = datetime.now()
            issue.updated_at = datetime.now()
            
            db.session.commit()
            
            # Emit socket event for real-time update
            socketio.emit('issue_updated', issue.to_dict())
            
            return jsonify({
                'success': True,
                'message': f'Issue #{issue_id} resolved successfully',
                'issue': issue.to_dict()
            })
            
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Error resolving issue: {str(e)}")
            return jsonify({'error': 'Internal server error'}), 500

    # Get all issues (for admin stats)
    @app.route('/api/admin/issues', methods=['GET'])
    @admin_token_required
    def get_all_issues_admin(current_user):
        try:
            issues = Issue.query.all()
            today = datetime.now().date()
            
            return jsonify({
                'issues': [issue.to_dict() for issue in issues],
                'stats': {
                    'total': len(issues),
                    'reported': Issue.query.filter_by(status='reported').count(),
                    'in_progress': Issue.query.filter_by(status='in_progress').count(),
                    'resolved': Issue.query.filter_by(status='resolved').count(),
                    'resolved_today': Issue.query.filter(
                        Issue.resolved_at >= today
                    ).count() if hasattr(Issue, 'resolved_at') else 0
                }
            })
        except Exception as e:
            app.logger.error(f"Error fetching admin issues: {str(e)}")
            return jsonify({'error': 'Internal server error'}), 500

    @app.route('/api/issues', methods=['GET'])
    @limiter.limit("100/minute")
    def get_issues():
        try:
            lat = float(request.args.get('lat', 12.9716))
            lng = float(request.args.get('lng', 77.5946))
            radius = float(request.args.get('radius', 5)) * 1000
            if not all(map(math.isfinite, (lat, lng, radius))) or not (-90 <= lat <= 90 and -180 <= lng <= 180 and 0 < radius <= 10000000):
                return jsonify({'error': 'Invalid location or radius'}), 400

            base_query = db.session.query(Issue)
            
            # Use proper GeoAlchemy2 geography casting
            base_query = base_query.filter(
                ST_DWithin(
                    cast(Issue.location, Geography(geometry_type='POINT', srid=4326)),
                    ST_GeogFromText(f'POINT({lng} {lat})'),
                    radius
                )
            )

            if status := request.args.get('status'):
                base_query = base_query.filter(Issue.status == status)
            if category := request.args.get('category'):
                base_query = base_query.filter(Issue.category == category)

            issues = base_query.all()
            return jsonify([issue.to_dict() for issue in issues])

        except ValueError as ve:
            app.logger.error(f"Value error: {str(ve)}")
            return jsonify({'error': 'Invalid parameters'}), 400
        except Exception as e:
            app.logger.error(f"Unexpected error: {str(e)}")
            traceback.print_exc()
            return jsonify({'error': 'Internal server error'}), 500

    @app.route('/api/issues', methods=['POST'])
    @limiter.limit("10/minute")
    def create_issue():
        try:
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify({'error': 'Invalid request'}), 400
            title, description, category = (data.get(k) for k in ('title', 'description', 'category'))
            if not isinstance(title, str) or not title.strip() or len(title) > 200 or not isinstance(description, str) or not description.strip() or len(description) > 300 or category not in ('roads', 'water', 'garbage', 'lighting', 'safety', 'obstructions'):
                return jsonify({'error': 'Invalid title, description or category'}), 400
            try:
                lat, lng = float(data['latitude']), float(data['longitude'])
                if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                return jsonify({'error': 'Invalid coordinates'}), 400
            issue = Issue(title=title.strip(), description=description.strip(), category=category,
                          latitude=lat, longitude=lng, location=f'SRID=4326;POINT({lng} {lat})',
                          status='reported')
            db.session.add(issue)
            db.session.commit()
            
            socketio.emit('new_issue', issue.to_dict())

            return jsonify(issue.to_dict()), 201

        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Error creating issue: {str(e)}")
            return jsonify({'error': 'Internal server error'}), 500

    # API endpoint to get exported data
    @app.route('/api/exported-issues', methods=['GET'])
    def get_exported_issues():
        """Get issues from exported structured data"""
        try:
            exported_data = []
            for issue in Issue.query.order_by(Issue.id).all():
                item = issue.to_dict()
                dt = exporter.parse_datetime(issue.created_at or datetime.now())
                item.update(Year=dt['year'], Month=dt['month'], Day=dt['day'], Date=dt['date'], Time=dt['time'])
                exported_data.append(item)
            return jsonify(exported_data)
        except Exception as e:
            app.logger.error(f"Error reading exported data: {str(e)}")
            return jsonify({'error': 'Could not read exported data'}), 500

    @app.route('/health')
    def health():
        try:
            db.session.execute(text('SELECT 1'))
            return jsonify({'status': 'ok'})
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify({'status': 'unavailable'}), 503

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        if request.path.startswith('/api/admin/') or request.path.startswith('/admin/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    # Initialize schema before serving traffic. Startup fails closed if database is unavailable.
    with app.app_context():
        with db.engine.begin() as conn:
            conn.execute(text('CREATE EXTENSION IF NOT EXISTS postgis'))
        db.create_all()
        with db.engine.begin() as conn:
            conn.execute(text('ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR(256)'))
            conn.execute(text('ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login TIMESTAMP WITH TIME ZONE'))
            conn.execute(text('ALTER TABLE issues ADD COLUMN IF NOT EXISTS resolved_by INTEGER REFERENCES users(id)'))
            conn.execute(text('ALTER TABLE issues ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMP WITH TIME ZONE'))
        email = os.environ.get('ADMIN_EMAIL', 'admin@publictrack.org').strip().lower()
        password = os.environ.get('ADMIN_PASSWORD')
        if password:
            if len(password) < 16:
                raise RuntimeError('ADMIN_PASSWORD must be at least 16 characters')
            admin = User.query.filter_by(email=email).first()
            if admin is None:
                admin = User(username='admin', email=email, is_admin=True)
                db.session.add(admin)
            if not admin.is_admin:
                raise RuntimeError('Configured admin email belongs to a non-admin account')
            if not admin.check_password(password):
                admin.set_password(password)
            db.session.commit()
        else:
            app.logger.warning('ADMIN_PASSWORD not set; no administrator is provisioned')
    return app

def check_database_connection(app):
    """Comprehensive test of database connectivity and features"""
    with app.app_context():
        try:
            # 1. Basic connection test
            db.session.execute(text('SELECT 1')).scalar()
            app.logger.info("✅ Basic database connection successful")
            
            # 2. PostGIS availability test
            postgis_version = db.session.execute(text('SELECT PostGIS_version()')).scalar()
            app.logger.info(f"✅ PostGIS available (version: {postgis_version})")
            
            # 3. Tables existence check - don't fail if columns missing
            try:
                required_tables = {'users', 'issues'}
                inspector = inspect(db.engine)
                existing_tables = set(inspector.get_table_names())
                
                missing_tables = required_tables - existing_tables
                if missing_tables:
                    app.logger.warning(f"⚠️ Missing tables: {missing_tables}")
                else:
                    app.logger.info("✅ All required tables exist")
            except Exception as e:
                app.logger.warning(f"⚠️ Table check warning: {e}")
            
            # 4. Spatial functions test
            try:
                test_point = 'POINT(77.5946 12.9716)'
                db.session.execute(
                    text("SELECT ST_DWithin(ST_GeogFromText(:point), ST_GeogFromText(:point), 1000)"),
                    {'point': test_point}
                ).scalar()
                app.logger.info("✅ Spatial functions working correctly")
            except Exception as e:
                app.logger.warning(f"⚠️ Spatial functions test skipped: {str(e)}")
            
            return True
            
        except Exception as e:
            app.logger.error(f"❌ Database connection failed: {str(e)}")
            return False

def find_free_port(host='127.0.0.1'):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, 0))
    port = s.getsockname()[1]
    s.close()
    return port

if __name__ == '__main__':
    app = create_app()
    socketio.run(app, host=os.environ.get('HOST', '127.0.0.1'),
                 port=int(os.environ.get('PORT', '5000')), debug=False, use_reloader=False)
