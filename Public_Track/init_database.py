"""Initialize the configured PostgreSQL/PostGIS database via the application factory."""
from app import create_app

if __name__ == '__main__':
    create_app()
    print('Database initialized.')
