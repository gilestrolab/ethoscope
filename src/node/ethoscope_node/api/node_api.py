"""
Node API Module

Handles node system management including information, daemon control,
configuration management, and system actions.
"""

import datetime
import os
import signal
import socket
import subprocess

import netifaces

from .base import BaseAPI, error_decorator

# System daemons configuration
# docker_container: maps to the companion Docker container's hostname and port
# on the Docker network. Used for health checks in Docker mode.
# None means the service has no Docker container equivalent.
SYSTEM_DAEMONS = {
    "ethoscope_backup_mysql": {
        "description": "The service that collects data from the ethoscope mariadb and syncs them with the node.",
        "conflicts_with": [],
        "docker_container": {"host": "ethoscope-node-backup", "port": 8090},
    },
    "ethoscope_backup_video": {
        "description": "The service that collects videos in h264 chunks from the ethoscopes and syncs them with the node",
        # Reason: all three rsync backup services serve their status on port 8093
        "conflicts_with": ["ethoscope_backup_unified", "ethoscope_backup_sqlite"],
        "docker_container": None,  # Covered by ethoscope_backup_unified in Docker
    },
    "ethoscope_backup_unified": {
        "description": "The service that collects videos and SQLite dbs from the ethoscopes and syncs them with the node",
        "conflicts_with": ["ethoscope_backup_video", "ethoscope_backup_sqlite"],
        "docker_container": {"host": "ethoscope-node-rsync-backup", "port": 8093},
    },
    "ethoscope_backup_sqlite": {
        "description": "The service that collects SQLite db from the ethoscopes and syncs them with the node",
        "conflicts_with": ["ethoscope_backup_unified", "ethoscope_backup_video"],
        "docker_container": None,  # Covered by ethoscope_backup_unified in Docker
    },
    "ethoscope_update_node": {
        "description": "The service used to update the nodes and the ethoscopes.",
        "conflicts_with": [],
        "docker_container": {"host": "ethoscope-node-update", "port": 8888},
    },
    "git-daemon.socket": {
        "description": "The GIT server that handles git updates for the node and ethoscopes.",
        "conflicts_with": [],
        "docker_container": {"host": "ethoscope-git-server", "port": 9418},
    },
    "ntpd": {
        "description": "The NTPd service is syncing time with the ethoscopes.",
        "conflicts_with": [],
        "docker_container": None,
    },
    "sshd": {
        "description": "The SSH daemon allows power users to access the node terminal from remote.",
        "conflicts_with": [],
        "docker_container": None,
    },
    "vsftpd": {
        "description": "The FTP server on the node, used to access the local ethoscope data",
        "conflicts_with": [],
        "docker_container": {"host": "ethoscope-vsftpd", "port": 21},
    },
    "ethoscope_virtuascope": {
        "description": "A virtual ethoscope running on the node. Useful for offline tracking",
        "conflicts_with": [],
        "docker_container": None,
    },
    "ethoscope_tunnel": {
        "description": "Cloudflare tunnel service for remote access to this node via the internet. Requires token.",
        "conflicts_with": [],
        "docker_container": None,
    },
    "ethoscope_sensor_virtual": {
        "description": "A virtual sensor collecting real world data about. Requires token.",
        "conflicts_with": [],
        "docker_container": None,
    },
}


class NodeAPI(BaseAPI):
    """API endpoints for node system management."""

    def register_routes(self):
        """Register node-related routes."""
        self.app.route("/node/<req>", method="GET")(self._node_info)
        self.app.route("/node-actions", method="POST")(self._node_actions)
        self.app.route("/node/config", method="GET")(self._get_node_config)

    @error_decorator
    def _node_info(self, req):
        """Handle various node information requests."""
        if req == "info":
            return self._get_node_system_info()
        elif req == "time":
            return {"time": datetime.datetime.now().isoformat()}
        elif req == "timestamp":
            return {"timestamp": datetime.datetime.now().timestamp()}
        elif req == "log":
            with os.popen("journalctl -u ethoscope_node -rb") as log:
                return {"log": log.read()}
        elif req == "daemons":
            return self._get_daemon_status()
        elif req == "folders":
            return self.config.content["folders"]
        elif req == "users":
            # Get users from database instead of configuration
            try:
                from ethoscope_node.utils.etho_db import ExperimentalDB

                db = ExperimentalDB()
                return db.getAllUsers(active_only=False, asdict=True)
            except Exception as e:
                self.logger.error(f"Error getting users from database: {e}")
                return {}
        elif req == "incubators":
            # Get incubators from database instead of configuration
            try:
                from ethoscope_node.utils.etho_db import ExperimentalDB

                db = ExperimentalDB()
                return db.getAllIncubators(active_only=False, asdict=True)
            except Exception as e:
                self.logger.error(f"Error getting incubators from database: {e}")
                return {}
        elif req == "sensors":
            return (
                self.sensor_scanner.get_all_devices_info()
                if self.sensor_scanner
                else {}
            )
        elif req == "commands":
            return self.config.content["commands"]
        elif req == "tunnel":
            # Delegate to tunnel utils
            if hasattr(self.server, "tunnel_utils") and self.server.tunnel_utils:
                return self.server.tunnel_utils.get_tunnel_status()
            else:
                return {"error": "Tunnel utilities not available"}
        else:
            raise NotImplementedError(f"Unknown node request: {req}")

    @error_decorator
    def _get_node_config(self):
        """Batched endpoint that returns all node configuration data in one request."""
        # Get users and incubators from database
        try:
            from ethoscope_node.utils.etho_db import ExperimentalDB

            db = ExperimentalDB()
            users_data = db.getAllUsers(active_only=False, asdict=True)
            incubators_data = db.getAllIncubators(active_only=False, asdict=True)
        except Exception as e:
            self.logger.error(f"Error getting data from database: {e}")
            users_data = {}
            incubators_data = {}

        return {
            "users": users_data,
            "incubators": incubators_data,
            "sensors": (
                self.sensor_scanner.get_all_devices_info()
                if self.sensor_scanner
                else {}
            ),
            "device_options": self.config.get_device_options(),
            "timestamp": datetime.datetime.now().timestamp(),
        }

    def _get_node_system_info(self):
        """Get comprehensive node system information."""
        try:
            # Disk usage
            with os.popen(f"df {self.results_dir} -h") as df:
                disk_free = df.read()
            disk_usage = disk_free.split("\n")[1].split()
        except Exception:
            disk_usage = []

        # Results directory status
        rdir = (
            self.results_dir
            if os.path.exists(self.results_dir)
            else f"{self.results_dir} is not available"
        )

        # Network interfaces
        cards = {}
        ips = []

        try:
            adapters_list = [
                [
                    i,
                    netifaces.ifaddresses(i)[17][0]["addr"],
                    netifaces.ifaddresses(i)[2][0]["addr"],
                ]
                for i in netifaces.interfaces()
                if 17 in netifaces.ifaddresses(i)
                and 2 in netifaces.ifaddresses(i)
                and netifaces.ifaddresses(i)[17][0]["addr"] != "00:00:00:00:00:00"
            ]

            for adapter_name, mac, ip in adapters_list:
                cards[adapter_name] = {"MAC": mac, "IP": ip}
                ips.append(ip)
        except Exception:
            pass

        # Git information
        try:
            with os.popen("git rev-parse --abbrev-ref HEAD") as df:
                git_branch = df.read().strip() or "Not detected"

            with os.popen("git rev-parse --short HEAD") as df:
                git_commit = df.read().strip() or "Not detected"

            with os.popen("git show -s --format=%ci HEAD") as df:
                git_date = df.read().strip() or "Not detected"

            with os.popen("git status -s -uno") as df:
                needs_update = df.read() != ""
        except Exception:
            git_branch = "Not detected"
            git_commit = "Not detected"
            git_date = "Not detected"
            needs_update = False

        # Service status
        try:
            if self.server.is_dockerized:
                active_since = "Running in Docker container"
            else:
                with os.popen("/usr/bin/systemctl status ethoscope_node.service") as df:
                    active_since = df.read().split("\n")[2]
        except Exception:
            active_since = "N/A. Probably not running through systemd"

        return {
            "active_since": active_since,
            "disk_usage": disk_usage,
            "RDIR": rdir,
            "IPs": ips,
            "CARDS": cards,
            "GIT_BRANCH": git_branch,
            "GIT_COMMIT": git_commit,
            "GIT_DATE": git_date,
            "NEEDS_UPDATE": needs_update,
        }

    def _check_container_health(self, host, port, timeout=2):
        """Check if a Docker container is reachable via TCP.

        Args:
            host (str): Container hostname on the Docker network.
            port (int): Port the container listens on.
            timeout (int): Connection timeout in seconds.

        Returns:
            str: "active" if reachable, "inactive" otherwise.
        """
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return "active"
        except (TimeoutError, ConnectionRefusedError, OSError):
            return "inactive"

    def _get_daemon_status(self):
        """Get status of system daemons.

        In Docker mode, uses TCP health checks against companion containers
        instead of systemctl. Services without a docker_container mapping
        are marked as not_available.
        """
        daemons = SYSTEM_DAEMONS.copy()
        is_dockerized = self.server.is_dockerized

        for daemon_name in daemons.keys():
            try:
                container = daemons[daemon_name].get("docker_container")

                if is_dockerized:
                    if container:
                        is_active = self._check_container_health(
                            container["host"], container["port"]
                        )
                        not_available = False
                    else:
                        is_active = "inactive"
                        not_available = True
                else:
                    with os.popen(f"/usr/bin/systemctl is-active {daemon_name}") as df:
                        is_active = df.read().strip()
                    not_available = False

                daemons[daemon_name].update(
                    {
                        "active": is_active,
                        "not_available": not_available,
                        "docker_managed": is_dockerized and container is not None,
                    }
                )
            except Exception:
                daemons[daemon_name].update(
                    {
                        "active": "unknown",
                        "not_available": False,
                        "docker_managed": False,
                    }
                )

        return daemons

    @error_decorator
    def _node_actions(self):
        """Handle various node actions."""
        action = self.get_request_json()
        action_type = action.get("action")

        if action_type == "restart":
            self.logger.info("User requested a service restart.")
            if self.server.is_dockerized:
                # Send SIGTERM to PID 1; Docker's restart policy will restart the container
                os.kill(1, signal.SIGTERM)
                return "Restarting Docker container..."
            else:
                with os.popen(
                    "sleep 1; /usr/bin/systemctl restart ethoscope_node.service"
                ) as po:
                    return po.read()

        elif action_type == "close":
            self.server._shutdown()

        elif action_type == "adduser":
            return self.config.add_user(action["userdata"])

        elif action_type == "addincubator":
            # Deprecated: incubators are now managed via /setup/add-incubator
            # and the dedicated Incubators tab
            return {"error": "Use the Incubators tab to manage incubators"}

        elif action_type == "addsensor":
            return self.config.add_sensor(action["sensordata"])

        elif action_type == "updatefolders":
            return self._update_folders(action["folders"])

        elif action_type == "exec_cmd":
            return self._execute_command(action["cmd_name"])

        elif action_type == "toggledaemon":
            return self._toggle_daemon(action["daemon_name"], action["status"])

        elif action_type == "toggle_tunnel":
            # Delegate to tunnel utils
            if hasattr(self.server, "tunnel_utils") and self.server.tunnel_utils:
                return self.server.tunnel_utils.toggle_tunnel(
                    action.get("enabled", False)
                )
            else:
                return {"success": False, "error": "Tunnel utilities not available"}

        elif action_type == "update_tunnel_config":
            # Delegate to tunnel utils
            if hasattr(self.server, "tunnel_utils") and self.server.tunnel_utils:
                return self.server.tunnel_utils.update_tunnel_config(
                    action.get("config", {})
                )
            else:
                return {"success": False, "error": "Tunnel utilities not available"}

        else:
            raise NotImplementedError(f"Unknown action: {action_type}")

    def _update_folders(self, folders):
        """Update folder configuration."""
        for folder in folders.keys():
            if os.path.exists(folders[folder]["path"]):
                self.config.content["folders"][folder]["path"] = folders[folder]["path"]

        self.config.save()
        return self.config.content["folders"]

    def _execute_command(self, cmd_name):
        """Execute a configured command."""
        cmd = self.config.content["commands"][cmd_name]["command"]
        self.logger.info(f"Executing command: {cmd}")

        try:
            # Reason: one merged pipe. Reading stderr to EOF before touching stdout
            # deadlocked any command printing more than a pipe buffer (~64 KiB) to
            # stdout: it blocked writing, never closed stderr, and never finished.
            with subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                shell=True,
            ) as po:
                yield from po.stdout
            yield "Done"
        except Exception as e:
            yield f"Error executing command: {e}"

    def _toggle_daemon(self, daemon_name, status):
        """Toggle system daemon on/off, enforcing service conflicts."""
        if self.server.is_dockerized:
            return "Service is managed by Docker Compose. Use docker compose to control it."

        result = []

        # If starting a daemon, check for and stop conflicting services
        if status and daemon_name in SYSTEM_DAEMONS:
            conflicts = SYSTEM_DAEMONS[daemon_name].get("conflicts_with", [])
            for conflicting_service in conflicts:
                # Check if conflicting service is running
                with os.popen(
                    f"/usr/bin/systemctl is-active {conflicting_service}"
                ) as df:
                    is_active = df.read().strip()

                if is_active == "active":
                    self.logger.info(
                        f"Stopping conflicting service {conflicting_service} "
                        f"before starting {daemon_name}"
                    )
                    with os.popen(
                        f"/usr/bin/systemctl stop {conflicting_service}"
                    ) as po:
                        stop_result = po.read()
                        result.append(f"Stopped {conflicting_service}: {stop_result}")

        # Now start or stop the requested daemon
        if status:
            cmd = f"/usr/bin/systemctl start {daemon_name}"
            self.logger.info(f"Starting daemon {daemon_name}")
        else:
            cmd = f"/usr/bin/systemctl stop {daemon_name}"
            self.logger.info(f"Stopping daemon {daemon_name}")

        with os.popen(cmd) as po:
            main_result = po.read()
            result.append(main_result)
            return "\n".join(result) if result else main_result
