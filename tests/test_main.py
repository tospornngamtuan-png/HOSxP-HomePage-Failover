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
            "pc1_url": "http://172.16.12.251/pthos",
            "pc2_url": "http://172.16.12.155/pthos",
            "pc3_url": "http://172.16.12.100/custom",
            "interval": "10",
        }

    def test_valid_config(self):
        main.validate_config(self.config)

    def test_rejects_invalid_pc_url(self):
        self.config["pc2_url"] = "172.16.12.155/pthos"
        with self.assertRaisesRegex(ValueError, "URL ของ PC2 ต้องเป็น URL เต็ม"):
            main.validate_config(self.config)

    def test_migrates_saved_primary_and_backup_to_pc_priority_fields(self):
        legacy = {
            "primary_ip": "172.16.12.251",
            "backup_ip": "172.16.12.155",
            "url_path": "/pthos",
        }
        normalized = main.normalize_config(legacy)
        self.assertEqual(normalized["pc1_url"], "http://172.16.12.251/pthos")
        self.assertEqual(normalized["pc2_url"], "http://172.16.12.155/pthos")
        self.assertEqual(normalized["pc3_url"], "")
        self.assertNotIn("primary_ip", normalized)
        self.assertNotIn("url_path", normalized)

    def test_selects_first_reachable_host_in_priority_order(self):
        probed = []

        def ping(host):
            probed.append(host)
            return host == "172.16.12.155"

        selected = main.choose_priority_host(
            main.configured_hosts(self.config), ping
        )
        self.assertEqual(selected, ("PC2", "http://172.16.12.155/pthos"))
        self.assertEqual(probed, ["172.16.12.251", "172.16.12.155"])

    def test_fails_over_to_pc3_then_returns_to_the_highest_reachable_pc(self):
        hosts = main.configured_hosts(self.config)
        reachable = {"172.16.12.100"}
        self.assertEqual(
            main.choose_priority_host(hosts, lambda host: host in reachable),
            ("PC3", "http://172.16.12.100/custom"),
        )
        reachable = {"172.16.12.155", "172.16.12.100"}
        self.assertEqual(
            main.choose_priority_host(hosts, lambda host: host in reachable),
            ("PC2", "http://172.16.12.155/pthos"),
        )
        reachable = {"172.16.12.251", "172.16.12.155", "172.16.12.100"}
        self.assertEqual(
            main.choose_priority_host(hosts, lambda host: host in reachable),
            ("PC1", "http://172.16.12.251/pthos"),
        )

    def test_returns_none_when_all_hosts_are_unreachable(self):
        selected = main.choose_priority_host(
            main.configured_hosts(self.config), lambda _host: False
        )
        self.assertIsNone(selected)

    def test_supports_ten_independent_full_pc_urls(self):
        self.config["pc10_url"] = "https://10.0.0.10:8443/separate/site"
        main.validate_config(self.config)
        hosts = main.configured_hosts(self.config)
        self.assertEqual(
            hosts[-1],
            ("PC10", "https://10.0.0.10:8443/separate/site", "10.0.0.10"),
        )
        selected = main.choose_priority_host(
            hosts, lambda hostname: hostname == "10.0.0.10"
        )
        self.assertEqual(selected, ("PC10", "https://10.0.0.10:8443/separate/site"))

    def test_connection_test_reads_both_urls_and_enabled_flag(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [("http://172.16.12.155/pthos",)],
            [("http://172.16.12.155/pthos",)],
            [("Y",)],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            settings = main.test_database_connection(self.config)
        self.assertEqual(
            settings,
            {
                "url": "http://172.16.12.155/pthos",
                "welcome_page": "http://172.16.12.155/pthos",
                "enabled": "Y",
            },
        )
        self.assertEqual(cursor.execute.call_args_list[0].args[1], ("WEB_ANNOUNCE_URL",))
        self.assertEqual(cursor.execute.call_args_list[1].args[1], ("welcome_page",))
        self.assertEqual(cursor.execute.call_args_list[2].args[1], ("use_web_announce",))
        connection.commit.assert_not_called()
        connection.close.assert_called_once()

    def test_connection_test_reports_missing_activation_row(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [("http://host/pthos",)],
            [("http://host/pthos",)],
            [],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            settings = main.test_database_connection(self.config)
        self.assertEqual(settings["enabled"], None)
        connection.commit.assert_not_called()

    def test_connection_test_rejects_duplicate_setting_rows(self):
        cursor = Mock()
        cursor.fetchall.return_value = [("url-one",), ("url-two",)]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "มากกว่า 1 แถว"):
                main.test_database_connection(self.config)
        connection.close.assert_called_once()

    def test_update_sets_url_and_inserts_missing_activation_flag(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [[("old-url",)], [("old-welcome",)], []]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            result = main.update_homepage_settings(self.config, "https://new.example/pthos")
        self.assertEqual(
            result,
            {
                "url": "https://new.example/pthos",
                "welcome_page": "https://new.example/pthos",
                "enabled": "Y",
                "url_changed": True,
                "welcome_page_changed": True,
                "enabled_changed": True,
            },
        )
        self.assertEqual(cursor.execute.call_count, 6)
        self.assertEqual(
            cursor.execute.call_args_list[3].args[1],
            ("https://new.example/pthos", "WEB_ANNOUNCE_URL", "old-url"),
        )
        self.assertEqual(
            cursor.execute.call_args_list[4].args[1],
            ("https://new.example/pthos", "welcome_page", "old-welcome"),
        )
        self.assertEqual(
            cursor.execute.call_args_list[5].args[1],
            ("use_web_announce", "Y"),
        )
        connection.commit.assert_called_once()
        connection.rollback.assert_not_called()

    def test_update_repairs_disabled_flag_even_if_url_is_already_correct(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [("https://same.example/pthos",)],
            [("https://same.example/pthos",)],
            [("N",)],
        ]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            result = main.update_homepage_settings(
                self.config, "https://same.example/pthos"
            )
        self.assertFalse(result["url_changed"])
        self.assertTrue(result["enabled_changed"])
        self.assertFalse(result["welcome_page_changed"])
        self.assertEqual(cursor.execute.call_count, 4)
        self.assertEqual(
            cursor.execute.call_args_list[3].args[1],
            ("Y", "use_web_announce", "N"),
        )
        connection.commit.assert_called_once()

    def test_update_refuses_to_insert_url_if_setting_row_is_missing(self):
        cursor = Mock()
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "ไม่พบ sys_var"):
                main.update_homepage_settings(self.config, "https://new.example/pthos")
        cursor.execute.assert_called_once()
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()

    def test_update_rolls_back_if_welcome_page_setting_is_missing(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [[("old-url",)], []]
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch("mysql.connector.connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "welcome_page"):
                main.update_homepage_settings(self.config, "https://new.example/pthos")
        self.assertEqual(cursor.execute.call_count, 2)
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()

if __name__ == "__main__":
    unittest.main()
