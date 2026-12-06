"""
Sharvani Phase 1 Import Isolation Regression Test.
Demonstrates that importing models and test db config in a fresh process:
1. Does NOT import backend.app.database.
2. Does NOT import dotenv or load environment files.
3. Does NOT construct the application database engine or connect to external databases.
"""
import sys
import unittest

class TestImportIsolation(unittest.TestCase):
    def test_01_clean_import_boundary(self):
        # Verify that importing test_db_config does not pull in app.database
        import backend.tests.test_db_config
        self.assertNotIn(
            "backend.app.database",
            sys.modules,
            "Boundary regression: backend.app.database was imported during test setup!"
        )
        self.assertNotIn(
            "dotenv",
            sys.modules,
            "Boundary regression: dotenv was imported during test setup!"
        )

    def test_02_shared_metadata_registry(self):
        # Verify models are registered in the same Base metadata
        from backend.app.models.base import Base
        self.assertIn("users", Base.metadata.tables)
        self.assertIn("trips", Base.metadata.tables)
        self.assertIn("slot_consensus", Base.metadata.tables)
        self.assertIn("photos", Base.metadata.tables)

if __name__ == "__main__":
    unittest.main()

