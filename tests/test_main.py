import unittest
from unittest.mock import Mock, patch

import main


class ConfigValidationTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "db_host": "127.0.0.1",
            "db_port": "3306",
            "db_name": "hos",
            "db_user": "admin",
            "db_password": "",
            "primary_ip": "172.16.12.251",
            "backup_ip": "172.16.12.155",
            "url_path": "/pthos",
            "interval": "10",
        }

    def test_valid_config(self):
        main.validate_config(self.config)

    def test_rejects_same_primary_and_backup(self):
        self.config["backup_ip"] = self.config["primary_ip"]
        with self.assertRaisesRegex(ValueError, "ต้องไม่เหมือนกัน"):
            main.validate_config(self.config)

    def test_monitor_requires_sql_target_before_it_can_start(self):
        self.assertIn("ยังไม่ได้ตั้งค่า SQL", main.monitor_configuration_error(self.config))

    def test_rejects_unsafe_sql_identifier_in_code_target(self):
        with patch.multiple(
            main,
            HOMEPAGE_TABLE="settings; DROP TABLE users",
            HOMEPAGE_URL_COLUMN="homepage_url",
            HOMEPAGE_FILTER_COLUMN="setting_key",
            HOMEPAGE_FILTER_VALUE="homepage",
        ):
            with self.assertRaisesRegex(RuntimeError, "ค่า table"):
                main.homepage_sql_target()

    def test_does_not_update_database_when_url_is_already_correct(self):
        cursor = Mock()
        cursor.fetchall.return_value = [("http://172.16.12.251/pthos",)]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch.multiple(
            main,
            HOMEPAGE_TABLE="settings",
            HOMEPAGE_URL_COLUMN="homepage_url",
            HOMEPAGE_FILTER_COLUMN="setting_key",
            HOMEPAGE_FILTER_VALUE="homepage",
        ), patch("mysql.connector.connect", return_value=connection):
            changed = main.update_url_if_needed(self.config, "http://172.16.12.251/pthos")
        self.assertFalse(changed)
        cursor.execute.assert_called_once()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()

    def test_refuses_to_update_when_filter_matches_multiple_rows(self):
        cursor = Mock()
        cursor.fetchall.return_value = [("one",), ("two",)]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch.multiple(
            main,
            HOMEPAGE_TABLE="settings",
            HOMEPAGE_URL_COLUMN="homepage_url",
            HOMEPAGE_FILTER_COLUMN="setting_key",
            HOMEPAGE_FILTER_VALUE="homepage",
        ), patch("mysql.connector.connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "พบข้อมูล 1 แถว"):
                main.update_url_if_needed(self.config, "new-url")
        cursor.execute.assert_called_once()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()

    def test_updates_only_when_selected_url_is_different(self):
        cursor = Mock()
        cursor.fetchall.return_value = [("old-url",)]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch.multiple(
            main,
            HOMEPAGE_TABLE="settings",
            HOMEPAGE_URL_COLUMN="homepage_url",
            HOMEPAGE_FILTER_COLUMN="setting_key",
            HOMEPAGE_FILTER_VALUE="homepage",
        ), patch("mysql.connector.connect", return_value=connection):
            changed = main.update_url_if_needed(self.config, "new-url")
        self.assertTrue(changed)
        self.assertEqual(cursor.execute.call_count, 2)
        self.assertEqual(
            cursor.execute.call_args_list[1].args[1],
            ("new-url", "homepage", "old-url"),
        )
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    def test_connection_test_only_opens_and_closes_database_connection(self):
        connection = Mock()
        with patch("mysql.connector.connect", return_value=connection) as connect:
            main.test_database_connection(self.config)
        connect.assert_called_once_with(
            host="127.0.0.1",
            port=3306,
            database="hos",
            user="admin",
            password="",
            connection_timeout=5,
        )
        connection.cursor.assert_not_called()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
