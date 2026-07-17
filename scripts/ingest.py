import sys
from pathlib import Path

# Add project root to Python path if running as script
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.database import engine, Base, SessionLocal
from app.versioning import create_document, ingest_version


def main():
    # Create tables if they don't exist
    Base.metadata.create_all(bind=engine)
    print("Database tables ready.")

    db = SessionLocal()
    try:
        doc = create_document("CT-200 Manual", db)
        print(f"Document ID: {doc.id}")

        v1_path = Path("data/ct200_manual_v1.pdf")
        if v1_path.exists():
            ingest_version(str(v1_path), doc.id, 1, db)
            print("Ingested v1")
        else:
            print("v1 PDF not found – skipping")

        v2_path = Path("data/ct200_manual_v2.pdf")
        if v2_path.exists():
            ingest_version(str(v2_path), doc.id, 2, db)
            print("Ingested v2")
        else:
            print("v2 PDF not found – skipping")

    except Exception as e:
        print(f"Error: {e}")
        db.rollback()
    finally:
        db.close()

if __name__ == "__main__":
    main()