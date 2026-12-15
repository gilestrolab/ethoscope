(function(){
    var incubatorsController = function($scope, $http, $timeout){

        // Statuses that count as "device is currently running an experiment"
        // for the purpose of locking incubator edits. Mirrors the API.
        var RUNNING_STATUSES = ['running', 'recording', 'streaming', 'initialising'];

        // Sentinel parent for a virtual "shoe box" that is not inside any
        // incubator. Mirrors ROOM in ethoscope_node/incubators/hierarchy.py.
        var ROOM = 'Room';

        // Initialize scope variables
        $scope.incubators = {};
        $scope.liveIncubators = {};   // live telemetry of discovered WiFi units, keyed by hostname
        $scope.sensors = {};
        $scope.devices = {};       // keyed by device id; carries status + experimental_info
        $scope.activeUsers = [];
        $scope.selectedIncubator = {};
        $scope.incubatorToDelete = null;
        $scope.searchText = '';
        $scope.showAll = false;
        $scope.showOffline = false;        // offline ethoscopes are placed by memory, not observation
        $scope.deviceLocations = {};       // device id -> {incubator, source, since, user, status}
        $scope.occupancyByName = {};       // incubator name -> {devices, boxes}, rebuilt when data lands
        $scope.unplacedDevices = [];       // devices no source can put anywhere
        $scope.expanded = {};              // incubator name -> detail row open?
        $scope.sortType = 'type';   // default: group by category, then name
        $scope.sortReverse = false;

        // Natural sort key: pad each run of digits so "Incubator 10" sorts
        // after "Incubator 9" (lexicographic order would put 10 before 9).
        function naturalKey(value) {
            var s = (value === null || value === undefined) ? '' : String(value);
            return s.toLowerCase().replace(/\d+/g, function(num) {
                return ('0000000000' + num).slice(-10);
            });
        }
        $scope.nameSortKey = function(incubator) {
            return naturalKey(incubator && incubator.name);
        };

        // orderBy predicate: the active column first, then name (natural order)
        // as a stable tiebreaker. For the 'type' column we sort on the derived
        // category (so legacy/hostname-bound rows group correctly), then name.
        $scope.sortPredicate = function() {
            if ($scope.sortType === 'type') {
                return [$scope.incubatorType, $scope.nameSortKey];
            }
            if ($scope.sortType === 'name') {
                return [$scope.nameSortKey];
            }
            return [$scope.sortType, $scope.nameSortKey];
        };

        // Filter function for incubators
        $scope.incubatorFilter = function(incubators, searchText, showAll) {
            if (!incubators) return [];

            var filtered = [];

            for (var key in incubators) {
                var inc = incubators[key];
                inc.key = key;

                if (!showAll && !inc.active) {
                    continue;
                }

                filtered.push(inc);
            }

            if (searchText) {
                filtered = filtered.filter(function(inc) {
                    var s = searchText.toLowerCase();
                    // Not a column any more, but searching for an incubator
                    // should still turn up the shoe boxes kept inside it.
                    var where = $scope.locationLabel(inc);
                    return (inc.name && inc.name.toLowerCase().indexOf(s) !== -1) ||
                           (where && where.toLowerCase().indexOf(s) !== -1) ||
                           (inc.owner && inc.owner.toLowerCase().indexOf(s) !== -1) ||
                           (inc.description && inc.description.toLowerCase().indexOf(s) !== -1);
                });
            }

            return filtered;
        };

        // Load incubators data
        var loadIncubators = function() {
            $http.get('/node/incubators')
                .then(function(response) {
                    $scope.incubators = response.data;
                    rebuildOccupancy();
                })
                .catch(function(error) {
                    console.error('Error loading incubators:', error);
                });
        };

        // Load active users for owner dropdown
        var loadUsers = function() {
            $http.get('/node/users')
                .then(function(response) {
                    var users = response.data;
                    $scope.activeUsers = [];
                    for (var key in users) {
                        if (users[key].active) {
                            $scope.activeUsers.push(users[key].fullname || users[key].name);
                        }
                    }
                    $scope.activeUsers.sort();
                })
                .catch(function(error) {
                    console.error('Error loading users:', error);
                });
        };

        // Load sensors to show association with incubators
        var loadSensors = function() {
            $http.get('/node/sensors')
                .then(function(response) {
                    $scope.sensors = response.data;
                })
                .catch(function(error) {
                    console.error('Error loading sensors:', error);
                });
        };

        // Load device list so the modal can show a "locked while running" banner.
        var loadDevices = function() {
            $http.get('/devices')
                .then(function(response) {
                    $scope.devices = response.data || {};
                })
                .catch(function(error) {
                    console.error('Error loading ethoscopes:', error);
                });
        };

        // Where each ethoscope is: current location while it runs, last known
        // incubator otherwise (the node's runs table covers devices that are
        // switched off and report nothing at all).
        var loadDeviceLocations = function() {
            $http.get('/devices/locations')
                .then(function(response) {
                    $scope.deviceLocations = response.data || {};
                    rebuildOccupancy();
                })
                .catch(function(error) {
                    console.error('Error loading device locations:', error);
                });
        };

        // Return the array of device names currently running in the given
        // incubator (matched by experimental_info.current.location).
        $scope.runningDevicesInIncubator = function(incubatorName) {
            var matches = [];
            if (!incubatorName || !$scope.devices) return matches;
            for (var id in $scope.devices) {
                var dev = $scope.devices[id];
                if (!dev) continue;
                var status = (dev.status || '').toLowerCase();
                if (RUNNING_STATUSES.indexOf(status) === -1) continue;
                var expInfo = dev.experimental_info || {};
                var current = expInfo.current || expInfo;
                if (current && current.location === incubatorName) {
                    matches.push(dev.name || dev.id || id);
                }
            }
            return matches;
        };

        // True if the currently selected incubator has running devices.
        $scope.isIncubatorLocked = function() {
            if (!$scope.selectedIncubator || !$scope.selectedIncubator._editing) return false;
            var name = $scope.selectedIncubator._originalName || $scope.selectedIncubator.name;
            return $scope.runningDevicesInIncubator(name).length > 0;
        };

        // Load live telemetry of discovered WiFi incubators, re-keyed by hostname.
        var loadLive = function() {
            $http.get('/incubators/live')
                .then(function(response) {
                    var live = response.data || {};
                    var byHost = {};
                    for (var id in live) {
                        var info = live[id];
                        var host = info.hostname || id;
                        byHost[host] = info;
                    }
                    $scope.liveIncubators = byHost;
                })
                .catch(function(error) {
                    console.error('Error loading live incubators:', error);
                });
        };

        // Live telemetry for a DB incubator record (bound by hostname), or null.
        $scope.liveForIncubator = function(incubator) {
            if (!incubator || !incubator.hostname) return null;
            return $scope.liveIncubators[incubator.hostname] || null;
        };

        // True if the live unit was successfully polled (status not offline).
        $scope.isLiveOnline = function(live) {
            return !!live && (live.status && live.status !== 'offline');
        };

        // Discovered WiFi units not yet bound to any incubator record.
        $scope.discoveredUnbound = function() {
            var bound = {};
            for (var key in $scope.incubators) {
                var h = $scope.incubators[key].hostname;
                if (h) bound[h] = true;
            }
            var out = [];
            for (var host in $scope.liveIncubators) {
                if (!bound[host]) out.push($scope.liveIncubators[host]);
            }
            return out;
        };

        // Discovered hostnames available to link in the modal: all live units
        // minus those already claimed by another incubator record (the currently
        // edited incubator's own binding is kept selectable).
        $scope.availableHostnames = function() {
            var ownHost = $scope.selectedIncubator ? $scope.selectedIncubator.hostname : null;
            var claimed = {};
            for (var key in $scope.incubators) {
                var h = $scope.incubators[key].hostname;
                if (h && h !== ownHost) claimed[h] = true;
            }
            return Object.keys($scope.liveIncubators).filter(function(host) {
                return !claimed[host];
            });
        };

        // Comma-joined hostnames of discovered-but-unbound units (for the banner).
        $scope.discoveredUnboundNames = function() {
            return $scope.discoveredUnbound().map(function(u) { return u.hostname; }).join(', ');
        };

        // --- Manual light control (smart units) ---------------------------------
        // The firmware holds a manual level until the schedule next flips on/off
        // and reports it as light_manual (-1 = following the schedule).

        $scope.lightIsManual = function(incubator) {
            var live = $scope.liveForIncubator(incubator);
            return !!live && typeof live.light_manual === 'number' && live.light_manual >= 0;
        };

        $scope.lightIsOn = function(incubator) {
            var live = $scope.liveForIncubator(incubator);
            if (!live) return false;
            if ($scope.lightIsManual(incubator)) return live.light_manual > 0;
            return live.light_level > 0;
        };

        // What the lights are doing now and when they next change, for the
        // table: {on, text, next, manual} or null when there is no regime.
        // It follows the schedule; only a manual override on a linked unit
        // is read from the unit itself, since that is the one case where the
        // schedule is knowingly not what the panel is doing.
        //
        // The template watches the result, and Angular compares watched
        // objects by identity: a fresh object on every call never settles and
        // ends in $rootScope:infdig, which took the whole page down. So the
        // same object is handed back for as long as what it says is unchanged.
        var lightStatusCache = {};
        $scope.lightStatus = function(incubator) {
            var fresh = computeLightStatus(incubator);
            if (!incubator) return fresh;
            var key = incubator.id !== undefined ? 'id:' + incubator.id : 'name:' + incubator.name;
            var cached = lightStatusCache[key];
            if (fresh && cached && cached.on === fresh.on && cached.manual === fresh.manual
                    && cached.text === fresh.text && cached.next === fresh.next) {
                return cached;
            }
            lightStatusCache[key] = fresh;
            return fresh;
        };

        function computeLightStatus(incubator) {
            if (!incubator || !incubator.lights_on || !incubator.lights_off) return null;
            var sched = window.EthoscopeLightCycle.status(
                incubator.light_period_minutes, incubator.light_cycle_anchor,
                incubator.lights_on, incubator.lights_off, Date.now());
            if (!sched) return null;
            var wait = sched.msToNext === null
                ? null : window.EthoscopeLightCycle.durationLabel(sched.msToNext);
            if ($scope.lightIsManual(incubator)
                    && $scope.isLiveOnline($scope.liveForIncubator(incubator))) {
                var on = $scope.lightIsOn(incubator);
                return {
                    on: on,
                    manual: true,
                    text: on ? 'Lights on' : 'Lights off',
                    next: wait === null ? 'set by hand' : 'set by hand, schedule resumes in ' + wait
                };
            }
            return {
                on: sched.on,
                manual: false,
                text: sched.on ? 'Lights on' : 'Lights off',
                next: wait === null ? 'constant light' : (sched.on ? 'off in ' : 'on in ') + wait
            };
        }

        // Refresh one unit's live snapshot straight from the firmware. The
        // scanner only polls every minute, too slow to reflect a command.
        var refreshLive = function(incubator) {
            if (!incubator || !incubator.hostname) return;
            $http.get('/incubator/' + encodeURIComponent(incubator.name) + '/telemetry')
                .then(function(response) {
                    var t = response.data || {};
                    if (t.result === 'error') return;
                    var live = $scope.liveIncubators[incubator.hostname];
                    if (live) angular.extend(live, t);
                });
        };

        // pct 0-100 holds that level; null hands control back to the schedule.
        $scope.setIncubatorLight = function(incubator, pct) {
            if (!incubator || !incubator.name) return;
            $http.post('/incubator/light-override', { name: incubator.name, pct: pct })
                .then(function(response) {
                    if (response.data.result !== 'success') {
                        alert('Error setting the lights: ' + (response.data.message || 'Unknown error'));
                        return;
                    }
                    // Mirror the command locally, then confirm against the unit.
                    var live = $scope.liveForIncubator(incubator);
                    if (live) {
                        live.light_manual = (pct === null) ? -1 : pct;
                        if (pct !== null) live.light_level = pct;
                    }
                    $timeout(function() { refreshLive(incubator); }, 1000);
                })
                .catch(function(error) {
                    console.error('Error setting the lights:', error);
                    alert('Error setting the lights. Please try again.');
                });
        };

        // Bulb button: off if currently lit, else on at the unit's max brightness.
        $scope.toggleIncubatorLight = function(incubator) {
            var live = $scope.liveForIncubator(incubator);
            var maxLight = (live && live.max_light > 0) ? live.max_light : 100;
            $scope.setIncubatorLight(incubator, $scope.lightIsOn(incubator) ? 0 : maxLight);
        };

        // Bind (or, with hostname null/empty, unbind) a DB record to a physical unit.
        // Pushes the incubator name into the unit's sensor location server-side.
        $scope.bindIncubator = function(name, hostname) {
            if (!name) return;
            $http.post('/incubator/bind', { name: name, hostname: hostname || null })
                .then(function(response) {
                    if (response.data.result === 'success') {
                        if ($scope.selectedIncubator) {
                            $scope.selectedIncubator.hostname = hostname || null;
                        }
                        loadIncubators();
                        loadLive();
                    } else {
                        alert('Error binding incubator: ' + (response.data.message || 'Unknown error'));
                    }
                })
                .catch(function(error) {
                    console.error('Error binding incubator:', error);
                    alert('Error binding incubator. Please try again.');
                });
        };

        // Manual schedule re-push to the bound firmware. Auto-push fires on save,
        // and the reconciler covers reboots — this is a power-user button.
        $scope.pushIncubatorSchedule = function(name) {
            if (!name) return;
            $http.post('/incubator/push-schedule', { name: name })
                .then(function(response) {
                    if (response.data.result === 'success') {
                        loadLive();
                    } else {
                        alert('Could not push schedule: ' +
                              (response.data.message || 'unit offline or unbound'));
                    }
                })
                .catch(function(error) {
                    console.error('Error pushing schedule:', error);
                    alert('Network error while pushing schedule.');
                });
        };

        // Get sensor associated with an incubator (matched by location field)
        $scope.getSensorForIncubator = function(incubatorName) {
            if (!incubatorName || !$scope.sensors) return null;
            var normalized = incubatorName.replace(/\s+/g, '_');
            for (var key in $scope.sensors) {
                if ($scope.sensors[key].location === normalized) {
                    return $scope.sensors[key];
                }
            }
            return null;
        };

        // What the incubator's own sensor currently reads. The sensor's *name*
        // is not interesting; its numbers are. Returns null when no sensor
        // reports from this incubator.
        $scope.sensorReading = function(incubator) {
            if (!incubator || !incubator.name) return null;
            var sensor = $scope.getSensorForIncubator(incubator.name);
            if (!sensor) return null;
            if (sensor.temperature === undefined || sensor.temperature === null) return null;
            return sensor;
        };

        // The sensor's light reading, for the tooltip of the Live cell. It is
        // a raw sensor value, not the state of the schedule, so it stays out
        // of the row itself.
        $scope.sensorLightTitle = function(incubator) {
            var s = $scope.sensorReading(incubator);
            return (s && s.light !== undefined && s.light !== null)
                ? ' — light sensor reads ' + s.light : '';
        };

        // Confirm delete incubator
        $scope.confirmDeleteIncubator = function(incubator) {
            $scope.incubatorToDelete = incubator;
        };

        // Delete incubator permanently
        $scope.deleteIncubator = function() {
            if (!$scope.incubatorToDelete) return;

            $http.post('/setup/delete-incubator', { name: $scope.incubatorToDelete.name })
                .then(function(response) {
                    if (response.data.result === 'success') {
                        $('#deleteIncubatorModal').modal('hide');
                        loadIncubators();
                    } else {
                        alert('Error deleting incubator: ' + (response.data.message || 'Unknown error'));
                    }
                })
                .catch(function(error) {
                    console.error('Error deleting incubator:', error);
                    alert('Error deleting incubator. Please try again.');
                });

            $scope.incubatorToDelete = null;
        };

        // Clear selected incubator (for add new). New incubators default to the
        // 'normal' category (manual, light only); binding a unit makes them smart.
        $scope.clearSelectedIncubator = function() {
            $scope.cyclePlot = null;
            $scope.selectedIncubator = {
                active: true,
                type: 'normal',
                parent: '',
                set_temp: null,
                light_regime: false,   // UI-only: OFF = constant darkness (DD)
                lights_on: null,
                lights_off: null,
                light_period_hours: 24,
                light_cycle_anchor: null,
                light_hours: null,     // UI-only: light phase of a non-24 h cycle
                anchor_date: null,     // UI-only: ZT0 as a Date
                plot_days: null,       // UI-only: rows drawn (empty = automatic)
                plot_from: null,       // UI-only: first day drawn (empty = automatic)
                fade_in_seconds: 1,
                fade_out_seconds: 1,
                max_light: 100,
                crepuscular: false,
                owner: ''
            };
        };

        // --- Category helpers --------------------------------------------------

        // An incubator is 'smart' when its category is smart or it is bound to a
        // physical WiFi unit. Falls back to 'normal' for legacy/unset records.
        $scope.isSmart = function(incubator) {
            if (!incubator) return false;
            return incubator.type === 'smart' || !!incubator.hostname;
        };

        // Display category for a record: 'smart' | 'normal' | 'virtual'.
        $scope.incubatorType = function(incubator) {
            if (!incubator) return 'normal';
            if ($scope.isSmart(incubator)) return 'smart';
            return incubator.type === 'virtual' ? 'virtual' : 'normal';
        };

        $scope.incubatorTypeTitle = function(type) {
            if (type === 'smart') return 'Smart: firmware-backed, light and temperature control';
            if (type === 'virtual') return 'Virtual: short-lived "shoe box", light only';
            return 'Normal: manually added, light only';
        };

        // --- Parenting helpers -------------------------------------------------
        // A virtual box normally sits inside a physical incubator; when it does
        // not, its parent is the Room sentinel. Mirrors incubators/hierarchy.py.

        $scope.isVirtual = function(incubator) {
            return $scope.incubatorType(incubator) === 'virtual';
        };

        // True when the box is inside a named incubator (i.e. not in the Room).
        $scope.hasParent = function(incubator) {
            if (!$scope.isVirtual(incubator)) return false;
            var parent = (incubator.parent || '').trim();
            return !!parent && parent.toLowerCase() !== ROOM.toLowerCase();
        };

        // Physical incubators a shoe box can be placed inside: everything that
        // is not itself virtual, minus the record being edited.
        $scope.parentCandidates = function() {
            var own = $scope.selectedIncubator
                ? ($scope.selectedIncubator._originalName || $scope.selectedIncubator.name)
                : null;
            var out = [];
            for (var key in $scope.incubators) {
                var inc = $scope.incubators[key];
                if ($scope.isVirtual(inc)) continue;
                if (own && inc.name === own) continue;
                out.push(inc.name);
            }
            return out.sort();
        };

        // The room the parent incubator is in ('' when unknown or unplaced).
        $scope.parentLocation = function(incubator) {
            if (!$scope.hasParent(incubator)) return '';
            var parent = $scope.incubators ? $scope.incubators[incubator.parent.trim()] : null;
            return parent ? (parent.location || '').trim() : '';
        };

        // Where an incubator actually is, in one string: the parent (and the
        // parent's own location) for a placed shoe box, its own location
        // otherwise, falling back to the Room for an unplaced box.
        $scope.locationLabel = function(incubator) {
            if (!incubator) return '';
            var own = (incubator.location || '').trim();
            if (!$scope.isVirtual(incubator)) return own;
            if (!$scope.hasParent(incubator)) return own || ROOM;

            var parentName = incubator.parent.trim();
            var parent = $scope.incubators ? $scope.incubators[parentName] : null;
            var parentLocation = parent ? (parent.location || '').trim() : '';
            return parentLocation ? parentName + ' (' + parentLocation + ')' : parentName;
        };

        // --- Occupancy: which ethoscopes sit in which incubator ------------------

        // Devices sort with the live ones on top, then by how recently they
        // were last in the place.
        function deviceOrder(a, b) {
            var liveA = a.source === 'current' ? 1 : 0;
            var liveB = b.source === 'current' ? 1 : 0;
            if (liveA !== liveB) return liveB - liveA;
            return (b.since || 0) - (a.since || 0);
        }

        // Rebuild the per-incubator occupancy from the incubator records + device
        // placements. Done on load rather than from the template so the 15 s poll
        // does not churn the digest with fresh objects.
        function rebuildOccupancy() {
            var byIncubator = {};
            var unplaced = [];

            angular.forEach($scope.deviceLocations, function(device) {
                if (!device) return;
                if (!device.incubator) {
                    unplaced.push(device);
                    return;
                }
                if (!byIncubator[device.incubator]) byIncubator[device.incubator] = [];
                byIncubator[device.incubator].push(device);
            });

            var take = function(name) {
                var devices = byIncubator[name] || [];
                delete byIncubator[name];
                return devices.sort(deviceOrder);
            };

            // Every record gets an entry, so an expanded row always has something
            // to say — even if that is "nothing has ever run in here".
            var occupancy = {};
            angular.forEach($scope.incubators, function(incubator) {
                if (!incubator || !incubator.name) return;
                occupancy[incubator.name] = {
                    devices: take(incubator.name),
                    boxes: []
                };
            });

            // A shoe box hangs off the incubator that holds it, so opening a
            // physical incubator also shows what is inside its boxes.
            angular.forEach($scope.incubators, function(box) {
                if (!$scope.isVirtual(box) || !$scope.hasParent(box)) return;
                var parent = occupancy[(box.parent || '').trim()];
                if (!parent) return;
                parent.boxes.push({
                    key: 'box:' + box.name,
                    record: box,
                    name: box.name,
                    devices: occupancy[box.name] ? occupancy[box.name].devices : []
                });
            });

            // Anything still left in byIncubator points at an incubator that no
            // longer exists. Nothing to report: the record was deleted on
            // purpose, and its past runs are history, not a fault.
            $scope.occupancyByName = occupancy;
            $scope.unplacedDevices = unplaced.sort(deviceOrder);
        }

        // --- Detail row ----------------------------------------------------------

        $scope.toggleExpanded = function(incubator) {
            if (!incubator || !incubator.name) return;
            $scope.expanded[incubator.name] = !$scope.expanded[incubator.name];
        };

        $scope.isExpanded = function(incubator) {
            return !!(incubator && $scope.expanded[incubator.name]);
        };

        $scope.isDeviceOffline = function(device) {
            // A device shut down from the node is as absent as an offline one.
            var status = (device && device.status || '').toLowerCase();
            return !!device && (status === 'offline' || status === 'shutdown');
        };

        // Offline ethoscopes are hidden unless asked for: they are placed by the
        // last run the node recorded, which says where the device was left, not
        // where it is.
        $scope.visibleDevices = function(devices) {
            if (!devices) return [];
            if ($scope.showOffline) return devices;
            return devices.filter(function(device) {
                return !$scope.isDeviceOffline(device);
            });
        };

        $scope.devicesIn = function(incubator) {
            var group = incubator ? $scope.occupancyByName[incubator.name] : null;
            return group ? $scope.visibleDevices(group.devices) : [];
        };

        $scope.boxesIn = function(incubator) {
            var group = incubator ? $scope.occupancyByName[incubator.name] : null;
            return group ? group.boxes : [];
        };

        // Ethoscopes shown for this incubator, including the ones in its boxes.
        $scope.occupancyCount = function(incubator) {
            var group = incubator ? $scope.occupancyByName[incubator.name] : null;
            if (!group) return 0;
            var n = $scope.visibleDevices(group.devices).length;
            angular.forEach(group.boxes, function(box) {
                n += $scope.visibleDevices(box.devices).length;
            });
            return n;
        };

        // How many were left out by the offline toggle, so the row can say so.
        $scope.hiddenOfflineCount = function(incubator) {
            if ($scope.showOffline) return 0;
            var group = incubator ? $scope.occupancyByName[incubator.name] : null;
            if (!group) return 0;
            var count = function(devices) {
                return (devices || []).filter($scope.isDeviceOffline).length;
            };
            var n = count(group.devices);
            angular.forEach(group.boxes, function(box) { n += count(box.devices); });
            return n;
        };

        $scope.isDeviceRunning = function(device) {
            return !!device && RUNNING_STATUSES.indexOf((device.status || '').toLowerCase()) !== -1;
        };

        // One line saying how sure we are that the device is still there.
        $scope.placementLabel = function(device) {
            if (!device) return '';
            if (device.source === 'current') return 'running here now';
            var when = $scope.formatDate(device.since);
            if (device.source === 'previous') {
                return when ? 'last ran here ' + when : 'last ran here';
            }
            return when ? 'last recorded here ' + when : 'last recorded here';
        };

        // Short absolute date from a unix timestamp; '' when unknown.
        $scope.formatDate = function(ts) {
            if (ts === null || ts === undefined || ts === '') return '';
            var d = new Date(Number(ts) * 1000);
            if (isNaN(d.getTime())) return '';
            return d.toLocaleDateString(undefined, {
                day: 'numeric', month: 'short', year: 'numeric'
            });
        };

        // Light-regime toggle switched ON with no times yet: seed a 12:12 LD
        // so the switch has an immediate, visible effect. Switching OFF keeps
        // the times in the model (they are simply not sent) so toggling back
        // ON restores them.
        $scope.onLightRegimeToggled = function() {
            var inc = $scope.selectedIncubator;
            if (!inc || !inc.light_regime) return;
            if (!inc.lights_on && !inc.lights_off) {
                inc.lights_on = timeStringToDate('09:00');
                inc.lights_off = timeStringToDate('21:00');
            }
            $scope.onPeriodChanged();
        };

        // ---- Cycles that are not 24 h long -------------------------------
        // The arithmetic lives in lightCycle.js. A cycle is saved with
        // lights_on = 00:00, so ZT0 is the first lights-on and lights_off is
        // the length of the light phase. All times are UTC.
        var LightCycle = window.EthoscopeLightCycle;

        function periodMinutesOf(inc) {
            var hours = parseFloat(inc && inc.light_period_hours);
            return (Number.isFinite(hours) && hours > 0) ? Math.round(hours * 60) : 1440;
        }

        $scope.isTCycle = function(inc) {
            return !!inc && periodMinutesOf(inc) !== 1440;
        };

        // The same question for a stored record (period in minutes).
        $scope.isTCycleRecord = function(rec) {
            var p = parseInt(rec && rec.light_period_minutes, 10);
            return Number.isFinite(p) && p > 0 && p !== 1440;
        };

        // "14 h light : 14 h dark" for the list, where the stored times of a
        // non-24 h cycle are offsets and would read as clock times.
        $scope.tCycleLabel = function(rec) {
            var p = parseInt(rec.light_period_minutes, 10);
            var n = LightCycle.normalise(p, Number(rec.light_cycle_anchor) || 0,
                                         rec.lights_on, rec.lights_off);
            return LightCycle.hoursLabel(n.lightMin) + ' h light : '
                 + LightCycle.hoursLabel(p - n.lightMin) + ' h dark';
        };

        function lightMinutesOf(inc) {
            var hours = parseFloat(inc.light_hours);
            return Number.isFinite(hours) ? Math.round(hours * 60) : NaN;
        }

        function anchorMsOf(inc) {
            return (inc.anchor_date instanceof Date && !isNaN(inc.anchor_date.getTime()))
                ? inc.anchor_date.getTime() : null;
        }

        $scope.darkHours = function(inc) {
            var dark = periodMinutesOf(inc) - lightMinutesOf(inc);
            return (Number.isFinite(dark) && dark > 0) ? LightCycle.hoursLabel(dark) : '';
        };

        // Why the cycle cannot be saved as it stands ('' when it can).
        $scope.cycleProblem = function(inc) {
            if (!inc || !inc.light_regime || !$scope.isTCycle(inc)) return '';
            return LightCycle.problem(periodMinutesOf(inc), lightMinutesOf(inc), anchorMsOf(inc));
        };

        // The usual lights-on, as minutes into the day. The time inputs hold
        // it as a Date whose local hours are the HH:MM the user typed.
        function usualLightsOnMinutes(inc) {
            var m = LightCycle.hhmmToMinutes(dateToTimeString(inc.lights_on));
            return m === null ? 9 * 60 : m;
        }

        // Fill ZT0: today's or tomorrow's usual lights-on, or this minute.
        $scope.setAnchor = function(which) {
            var inc = $scope.selectedIncubator;
            var now = Date.now(), day = 86400000;
            var ms;
            if (which === 'now') {
                ms = Math.floor(now / 60000) * 60000;
            } else {
                ms = Math.floor(now / day) * day + usualLightsOnMinutes(inc) * 60000
                   + (which === 'tomorrow' ? day : 0);
            }
            inc.anchor_date = new Date(ms);
            $scope.updateCyclePlot();
        };

        // Leaving 24 h for the first time: the light phase keeps its length
        // and ZT0 is today's lights-on, so the new cycle carries on from the
        // one the animals are already on.
        $scope.onPeriodChanged = function() {
            var inc = $scope.selectedIncubator;
            if (inc && inc.light_regime && $scope.isTCycle(inc)) {
                if (!Number.isFinite(parseFloat(inc.light_hours))) {
                    var on = usualLightsOnMinutes(inc);
                    var off = LightCycle.hhmmToMinutes(dateToTimeString(inc.lights_off));
                    var light = (off === null) ? 720 : ((off - on) % 1440 + 1440) % 1440;
                    inc.light_hours = (light || 720) / 60;
                }
                if (anchorMsOf(inc) === null) {
                    $scope.setAnchor('today');
                    return;
                }
            }
            $scope.updateCyclePlot();
        };

        $scope.cyclePlot = null;
        $scope.updateCyclePlot = function() {
            var inc = $scope.selectedIncubator;
            $scope.cyclePlot = (inc && inc.light_regime && $scope.isTCycle(inc))
                ? LightCycle.plot(periodMinutesOf(inc), lightMinutesOf(inc), anchorMsOf(inc), Date.now(), {
                      days: parseInt(inc.plot_days, 10),
                      startMs: (inc.plot_from instanceof Date && !isNaN(inc.plot_from.getTime()))
                          ? inc.plot_from.getTime() : null
                  })
                : null;
        };

        function escapeHtml(text) {
            return String(text === null || text === undefined ? '' : text)
                .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;');
        }

        // A sheet for the incubator door: the picture as drawn in the form,
        // with the numbers needed to read it, opened in its own window and
        // sent to the printer (or saved as PDF from the print dialog).
        $scope.printCyclePlot = function() {
            var inc = $scope.selectedIncubator;
            var svg = document.querySelector('#incubatorModal .cycle-plot svg');
            if (!inc || !$scope.cyclePlot || !svg) return;
            var period = periodMinutesOf(inc), light = lightMinutesOf(inc);
            var html = '<!doctype html><html><head><meta charset="utf-8">'
                + '<title>' + escapeHtml(inc.name || 'Incubator') + ' light cycle</title>'
                + '<style>'
                + '@page { margin: 15mm; }'
                + 'body { font-family: Helvetica, Arial, sans-serif; color: #111; margin: 0; }'
                + 'h1 { font-size: 22pt; margin: 0 0 2mm; }'
                + 'p { font-size: 11pt; margin: 0 0 1.5mm; }'
                + 'svg { display: block; width: 100%; height: auto; max-height: 215mm; margin: 5mm 0 3mm; }'
                + '.key { font-size: 10pt; } .small { font-size: 9pt; color: #555; }'
                + '</style></head><body>'
                + '<h1>' + escapeHtml(inc.name || 'Incubator') + '</h1>'
                + '<p><strong>' + LightCycle.hoursLabel(period) + ' h cycle:</strong> '
                + LightCycle.hoursLabel(light) + ' h light, '
                + LightCycle.hoursLabel(period - light) + ' h dark</p>'
                + '<p><strong>First lights-on (ZT0):</strong> '
                + escapeHtml($scope.formatAnchor(anchorMsOf(inc) / 1000)) + '</p>'
                + svg.outerHTML
                + '<p class="key">One row per clock day. All times are UTC. '
                + '<span style="color:#b8900f">&#9632;</span> lights on &nbsp;'
                + '<span style="color:#39424e">&#9632;</span> lights off &nbsp;'
                + '<span style="color:#d9534f">&#9660;</span> ZT0'
                + ($scope.cyclePlot.hasBefore ? ' &nbsp; Pale: before ZT0.' : '') + '</p>'
                + '<p class="key">' + escapeHtml($scope.cyclePlot.summary) + '</p>'
                + '<p class="small">Printed ' + escapeHtml($scope.formatAnchor(Date.now() / 1000)) + '</p>'
                + '</body></html>';
            var win = window.open('', '_blank');
            if (!win) {
                alert('The browser blocked the print window. Allow pop-ups for this page and try again.');
                return;
            }
            win.document.open();
            win.document.write(html);
            win.document.close();
            // The "now" marker is true only at the moment of printing.
            var nowLines = win.document.querySelectorAll('line[stroke="#1f8fff"]');
            for (var i = 0; i < nowLines.length; i++) nowLines[i].parentNode.removeChild(nowLines[i]);
            var todayLabels = win.document.querySelectorAll('text[font-weight="bold"]');
            for (var j = 0; j < todayLabels.length; j++) {
                todayLabels[j].setAttribute('font-weight', 'normal');
                todayLabels[j].setAttribute('fill', '#777');
            }
            win.focus();
            setTimeout(function() { win.print(); }, 250);
        };

        // Switching category in the modal: a box needs a parent (Room by
        // default), anything else has none.
        $scope.onTypeChanged = function() {
            if (!$scope.selectedIncubator) return;
            $scope.selectedIncubator.parent =
                $scope.selectedIncubator.type === 'virtual' ? ($scope.selectedIncubator.parent || ROOM) : '';
        };

        // Convert firmware minutes-of-day (0–1440) to an HH:MM display string.
        $scope.minutesToTime = function(mins) {
            var m = parseInt(mins, 10);
            if (!Number.isFinite(m)) return '—';
            m = ((m % 1440) + 1440) % 1440;
            return ('0' + Math.floor(m / 60)).slice(-2) + ':' + ('0' + (m % 60)).slice(-2);
        };

        // Adopt a discovered (unbound) smart unit: create a smart record bound to
        // the unit, seeding the node record from the unit's current firmware state
        // so we do not disrupt a running schedule. One-click "Add & bind".
        $scope.adoptDiscovered = function(unit) {
            if (!unit || !unit.hostname) return;
            var payload = {
                name: unit.name || unit.hostname,
                hostname: unit.hostname,
                type: 'smart'
            };
            // Seed schedule + temperature from live telemetry where available.
            if (unit.lights_on !== undefined && unit.lights_off !== undefined) {
                payload.lights_on = $scope.minutesToTime(unit.lights_on);
                payload.lights_off = $scope.minutesToTime(unit.lights_off);
            }
            if (unit.light_period_minutes) payload.light_period_minutes = parseInt(unit.light_period_minutes, 10);
            if (unit.max_light !== undefined) payload.max_light = parseInt(unit.max_light, 10);
            if (unit.crepuscular !== undefined) payload.crepuscular = unit.crepuscular ? 1 : 0;
            if (unit.fade_in_ms !== undefined) payload.fade_in_seconds = Math.round(unit.fade_in_ms / 1000);
            if (unit.fade_out_ms !== undefined) payload.fade_out_seconds = Math.round(unit.fade_out_ms / 1000);
            if (unit.set_temp !== undefined && unit.set_temp !== null) payload.set_temp = unit.set_temp;

            $http.post('/setup/add-incubator', payload)
                .then(function(response) {
                    if (response.data.result === 'success') {
                        loadIncubators();
                        loadLive();
                    } else {
                        alert('Error adopting incubator: ' + (response.data.message || 'Unknown error'));
                    }
                })
                .catch(function(error) {
                    console.error('Error adopting incubator:', error);
                    alert('Error adopting incubator. Please try again.');
                });
        };

        // Edit incubator - convert DB types to Angular model types
        $scope.editIncubator = function(incubator) {
            $scope.selectedIncubator = angular.copy(incubator);
            $scope.selectedIncubator._editing = true;
            $scope.selectedIncubator._originalName = incubator.name;

            // Convert active from integer (0/1) to boolean for checkbox
            $scope.selectedIncubator.active = !!incubator.active;

            // Convert time strings ("HH:MM") to Date objects for input[type=time]
            $scope.selectedIncubator.lights_on = timeStringToDate(incubator.lights_on);
            $scope.selectedIncubator.lights_off = timeStringToDate(incubator.lights_off);
            // A regime exists iff both times are set; otherwise the box is in DD.
            $scope.selectedIncubator.light_regime =
                !!($scope.selectedIncubator.lights_on && $scope.selectedIncubator.lights_off);

            // Period: stored in minutes, edited in hours.
            var periodMin = parseInt(incubator.light_period_minutes, 10);
            if (!Number.isFinite(periodMin) || periodMin <= 0) periodMin = 1440;
            $scope.selectedIncubator.light_period_hours = periodMin / 60;

            // Anchor: keep raw unix timestamp (REAL in DB); template renders it.
            $scope.selectedIncubator.light_cycle_anchor =
                (incubator.light_cycle_anchor !== undefined && incubator.light_cycle_anchor !== null)
                    ? Number(incubator.light_cycle_anchor)
                    : null;

            // A non-24 h cycle is edited as ZT0 + hours of light. Its stored
            // times are offsets, so the clock-time inputs (hidden meanwhile)
            // are given the clock times of the first cycle instead.
            $scope.selectedIncubator.light_hours = null;
            $scope.selectedIncubator.anchor_date = null;
            if (periodMin !== 1440 && $scope.selectedIncubator.light_cycle_anchor !== null
                    && $scope.selectedIncubator.light_regime) {
                var cycle = LightCycle.normalise(periodMin, $scope.selectedIncubator.light_cycle_anchor,
                                                 incubator.lights_on, incubator.lights_off);
                var zt0 = new Date(Math.round(cycle.anchorMs / 60000) * 60000);
                var onMin = zt0.getUTCHours() * 60 + zt0.getUTCMinutes();
                $scope.selectedIncubator.anchor_date = zt0;
                // What was loaded, so an untouched cycle is saved back exactly
                // as stored: the form rounds ZT0 to the minute, and a rounded
                // value would count as an edit of a locked schedule.
                $scope.selectedIncubator._storedCycle = {
                    periodMin: periodMin,
                    lightMin: cycle.lightMin,
                    anchorMs: zt0.getTime(),
                    lights_on: incubator.lights_on,
                    lights_off: incubator.lights_off,
                    anchor: $scope.selectedIncubator.light_cycle_anchor
                };
                $scope.selectedIncubator.light_hours = cycle.lightMin ? cycle.lightMin / 60 : null;
                $scope.selectedIncubator.lights_on = timeStringToDate(LightCycle.minutesToHHMM(onMin));
                $scope.selectedIncubator.lights_off =
                    timeStringToDate(LightCycle.minutesToHHMM((onMin + cycle.lightMin) % 1440));
            }
            $scope.onPeriodChanged();

            // Phase-2 fade timing + peak brightness. Defaults match the firmware.
            $scope.selectedIncubator.fade_in_seconds =
                Number.isFinite(parseInt(incubator.fade_in_seconds, 10))
                    ? parseInt(incubator.fade_in_seconds, 10) : 1;
            $scope.selectedIncubator.fade_out_seconds =
                Number.isFinite(parseInt(incubator.fade_out_seconds, 10))
                    ? parseInt(incubator.fade_out_seconds, 10) : 1;
            $scope.selectedIncubator.max_light =
                Number.isFinite(parseInt(incubator.max_light, 10))
                    ? parseInt(incubator.max_light, 10) : 100;
            // Crepuscular toggle — bool in the UI, int 0/1 on the wire.
            $scope.selectedIncubator.crepuscular = !!incubator.crepuscular;

            // Category + temperature setpoint. Default legacy/unset records to
            // 'normal'; a bound record reads as 'smart' via isSmart().
            $scope.selectedIncubator.type = incubator.type || 'normal';
            // Parent: only meaningful for a virtual box, which always declares
            // one — the Room when it is not inside another incubator.
            $scope.selectedIncubator.parent =
                ($scope.selectedIncubator.type === 'virtual')
                    ? (incubator.parent || ROOM) : '';
            $scope.selectedIncubator.set_temp =
                (incubator.set_temp !== undefined && incubator.set_temp !== null)
                    ? Number(incubator.set_temp)
                    : null;
        };

        // Format a unix timestamp for display in the modal. Returns '—' if absent.
        $scope.formatAnchor = function(ts) {
            if (ts === null || ts === undefined || ts === '') return '—';
            var d = new Date(Number(ts) * 1000);
            if (isNaN(d.getTime())) return '—';
            return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
        };

        // Save incubator (add or update)
        $scope.saveIncubator = function() {
            var data = $scope.selectedIncubator;

            // Convert Date objects back to HH:MM strings for the API. With the
            // light-regime toggle OFF send empty times: that is "no light
            // control" (DD) for both the node and the firmware.
            var lightsOn = data.light_regime ? dateToTimeString(data.lights_on) : '';
            var lightsOff = data.light_regime ? dateToTimeString(data.lights_off) : '';

            // Period in hours → minutes. Reject NaN/non-finite back to 24h.
            var periodMinutes = periodMinutesOf(data);

            // A non-24 h cycle starts with lights-on at ZT0, so the stored
            // offsets are 00:00 and the length of the light phase.
            var anchor = null;
            if (data.light_regime && periodMinutes !== 1440) {
                var problem = $scope.cycleProblem(data);
                if (problem) {
                    alert(problem);
                    return;
                }
                var stored = data._storedCycle;
                if (stored && stored.periodMin === periodMinutes
                        && stored.lightMin === lightMinutesOf(data)
                        && stored.anchorMs === anchorMsOf(data)) {
                    lightsOn = stored.lights_on;
                    lightsOff = stored.lights_off;
                    anchor = stored.anchor;
                } else {
                    lightsOn = '00:00';
                    lightsOff = LightCycle.minutesToHHMM(lightMinutesOf(data));
                    anchor = Math.round(anchorMsOf(data) / 1000);
                }
            }

            var onSuccess = function() {
                $('#incubatorModal').modal('hide');
                loadIncubators();
                $scope.clearSelectedIncubator();
            };

            var onLocked = function(devices) {
                alert('Cannot save: light schedule is locked because device(s) '
                      + 'currently running in this incubator: ' + (devices || []).join(', '));
            };

            if (data._editing) {
                var updatePayload = {
                    original_name: data._originalName,
                    name: data.name,
                    location: data.location || '',
                    owner: data.owner || '',
                    description: data.description || '',
                    lights_on: lightsOn,
                    lights_off: lightsOff,
                    light_period_minutes: periodMinutes,
                    active: data.active ? 1 : 0,
                    fade_in_seconds: parseInt(data.fade_in_seconds, 10) || 0,
                    fade_out_seconds: parseInt(data.fade_out_seconds, 10) || 0,
                    max_light: Math.max(0, Math.min(100, parseInt(data.max_light, 10) || 100)),
                    crepuscular: data.crepuscular ? 1 : 0,
                    type: data.type || 'normal',
                    parent: data.type === 'virtual' ? (data.parent || ROOM) : ''
                };
                // Temperature setpoint — smart units only. Empty clears it.
                if ($scope.isSmart(data)) {
                    updatePayload.set_temp =
                        (data.set_temp === null || data.set_temp === undefined || data.set_temp === '')
                            ? '' : Number(data.set_temp);
                }
                // ZT0 of a non-24 h cycle. A 24 h cycle has none; the server
                // clears whatever was stored.
                if (anchor !== null) {
                    updatePayload.light_cycle_anchor = anchor;
                }

                $http.post('/setup/update-incubator', updatePayload)
                    .then(function(response) {
                        if (response.data.result === 'success') {
                            onSuccess();
                        } else if (response.data.code === 'incubator_busy') {
                            onLocked(response.data.devices);
                        } else {
                            alert('Error updating incubator: ' + (response.data.message || 'Unknown error'));
                        }
                    })
                    .catch(function(error) {
                        console.error('Error updating incubator:', error);
                        alert('Error updating incubator. Please try again.');
                    });
            } else {
                var addPayload = {
                    name: data.name,
                    location: data.location || '',
                    owner: data.owner || '',
                    description: data.description || '',
                    lights_on: lightsOn,
                    lights_off: lightsOff,
                    light_period_minutes: periodMinutes,
                    fade_in_seconds: parseInt(data.fade_in_seconds, 10) || 0,
                    fade_out_seconds: parseInt(data.fade_out_seconds, 10) || 0,
                    max_light: Math.max(0, Math.min(100, parseInt(data.max_light, 10) || 100)),
                    crepuscular: data.crepuscular ? 1 : 0,
                    type: data.type || 'normal',
                    parent: data.type === 'virtual' ? (data.parent || ROOM) : ''
                };
                if ($scope.isSmart(data) && data.set_temp !== null && data.set_temp !== undefined && data.set_temp !== '') {
                    addPayload.set_temp = Number(data.set_temp);
                }
                if (anchor !== null) {
                    addPayload.light_cycle_anchor = anchor;
                }

                $http.post('/setup/add-incubator', addPayload)
                    .then(function(response) {
                        if (response.data.result === 'success') {
                            onSuccess();
                        } else {
                            alert('Error adding incubator: ' + (response.data.message || 'Unknown error'));
                        }
                    })
                    .catch(function(error) {
                        console.error('Error adding incubator:', error);
                        alert('Error adding incubator. Please try again.');
                    });
            }
        };

        /**
         * Convert an HH:MM time string to a Date object for Angular input[type=time].
         * Angular requires Date objects for time inputs, not strings.
         * Returns null if the value is empty or invalid.
         */
        function timeStringToDate(val) {
            if (!val || val === '') return null;
            var str = String(val);
            // Handle ISO date strings like "1970-01-01T08:00:00.000Z"
            var tIndex = str.indexOf('T');
            if (tIndex !== -1) {
                str = str.substring(tIndex + 1);
            }
            var parts = str.split(':');
            if (parts.length >= 2) {
                var h = parseInt(parts[0], 10);
                var m = parseInt(parts[1], 10);
                if (!isNaN(h) && !isNaN(m) && h >= 0 && h <= 23 && m >= 0 && m <= 59) {
                    var d = new Date(1970, 0, 1, h, m, 0);
                    return d;
                }
            }
            return null;
        }

        /**
         * Convert a Date object (or string) back to HH:MM string for the API.
         */
        function dateToTimeString(val) {
            if (!val) return '';
            if (val instanceof Date) {
                var h = ('0' + val.getHours()).slice(-2);
                var m = ('0' + val.getMinutes()).slice(-2);
                return h + ':' + m;
            }
            // Already a string - normalize
            var str = String(val);
            var tIndex = str.indexOf('T');
            if (tIndex !== -1) {
                str = str.substring(tIndex + 1);
            }
            var parts = str.split(':');
            if (parts.length >= 2) {
                return ('0' + parseInt(parts[0], 10)).slice(-2) + ':' + ('0' + parseInt(parts[1], 10)).slice(-2);
            }
            return '';
        }

        /**
         * Format a time value for display in templates.
         * Handles Date objects, ISO strings, and HH:MM strings.
         */
        $scope.formatTime = function(val) {
            return dateToTimeString(val);
        };

        // Live telemetry polling (every 15 s). Rescheduled recursively and
        // cancelled on view destroy.
        var livePoll = null;
        var startLivePolling = function() {
            loadLive();
            loadDeviceLocations();
            livePoll = $timeout(startLivePolling, 15000);
        };
        $scope.$on('$destroy', function() {
            if (livePoll) $timeout.cancel(livePoll);
        });

        // Initial load
        loadIncubators();
        loadUsers();
        loadSensors();
        loadDevices();
        startLivePolling();
    };

    angular.module('flyApp').controller('incubatorsController', incubatorsController);
}());
