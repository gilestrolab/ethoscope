(function() {
    'use strict';

    var app = angular.module('flyApp');

    /**
     * Drives Management -> Files on the node.
     *
     * The node returns one summary per run (an experiment's folder), never one row
     * per file: a node holds tens of thousands of video chunks and drawing a row for
     * each made the old page unusable. Runs are grouped by ethoscope or by month into
     * collapsed sections; a section's rows are only drawn once it is opened, and a
     * run's files are only fetched once it is expanded.
     *
     * Deleting is the node's decision: this service sends either the runs the user
     * ticked or an age, and the node recomputes what goes from its own folders,
     * holds back anything still arriving, and leaves a record in each folder so the
     * backup does not copy it back.
     */
    app.factory('nodeFilesService', function($http, ethoscopeStorageService) {

        var humanBytes = ethoscopeStorageService.humanBytes;

        function freshState(root) {
            return {
                root: root || 'results',
                loading: true,
                error: null,
                data: {runs: [], other: []},
                groupBy: 'ethoscope',     // ethoscope | month
                search: '',
                showDeleted: false,
                groups: [],
                open: {},                 // group key -> true
                expanded: {},             // rel_dir -> true
                chunksOpen: {},           // rel_dir -> true (merged chunks listed)
                runFiles: {},             // rel_dir -> {loading, files, error}
                selected: {},             // rel_dir -> true
                otherSelected: {},        // path -> true
                age: {days: null, report: null, checking: false},
                confirm: null,            // {kind, title, runs, bytes, body}
                working: false,
                result: null
            };
        }

        function pad(n) { return (n < 10 ? '0' : '') + n; }

        /** "2025-07-18_12-07-07" -> "2025-07-18 12:07". */
        function runDate(date) {
            if (!date) { return ''; }
            var p = date.split('_');
            return p[0] + (p[1] ? ' ' + p[1].slice(0, 5).replace('-', ':') : '');
        }

        /** Epoch seconds -> "YYYY-MM-DD" in the browser's time zone. */
        function day(epoch) {
            if (!epoch) { return ''; }
            var d = new Date(epoch * 1000);
            return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
        }

        function isDeleted(run) { return !run.n_files && !!run.pruned_at; }

        function matches(run, needle) {
            if (!needle) { return true; }
            return (run.name + ' ' + run.machine_id + ' ' + run.date)
                .toLowerCase().indexOf(needle) !== -1;
        }

        function newSection(key) {
            return {key: key, runs: [], bytes: 0, newest: 0, deleted: 0};
        }

        function addRun(section, run) {
            section.runs.push(run);
            section.bytes += run.size_bytes || 0;
            section.newest = Math.max(section.newest, run.data_mtime || 0);
            if (isDeleted(run)) { section.deleted += 1; }
        }

        function newestFirst(a, b) { return a.date < b.date ? 1 : -1; }

        /**
         * Rebuild the sections from the loaded runs and the current filters.
         *
         * "By ethoscope" groups by name, then by machine id inside it: re-burning
         * an SD card gives a name a new id, and the two machines' runs must stay
         * apart. A name with one id shows its runs directly; a name with several
         * shows one sub-section per id (``group.machines``), newest first.
         */
        function regroup(state) {
            var needle = (state.search || '').trim().toLowerCase();
            var byMonth = state.groupBy === 'month';
            var byKey = {};
            // Names used by more than one machine: only those need their IDs shown.
            var ids = {};
            (state.data.runs || []).forEach(function(run) {
                (ids[run.name] = ids[run.name] || {})[run.machine_id] = true;
            });
            state.sharedNames = {};
            Object.keys(ids).forEach(function(name) {
                if (Object.keys(ids[name]).length > 1) { state.sharedNames[name] = true; }
            });
            (state.data.runs || []).forEach(function(run) {
                if (!state.showDeleted && isDeleted(run)) { return; }
                if (!matches(run, needle)) { return; }
                var key = byMonth ? run.date.slice(0, 7) : run.name;
                var group = byKey[key] || (byKey[key] = newSection(key));
                addRun(group, run);
                if (!byMonth) {
                    group.name = run.name;
                    group.byId = group.byId || {};
                    var machine = group.byId[run.machine_id] ||
                        (group.byId[run.machine_id] = newSection(key + ' ' + run.machine_id));
                    machine.machine_id = run.machine_id;
                    addRun(machine, run);
                }
            });

            var groups = Object.keys(byKey).map(function(k) { return byKey[k]; });
            groups.forEach(function(g) {
                g.runs.sort(newestFirst);
                g.sections = [g];  // what the page draws a table for
                if (g.byId) {
                    g.machines = Object.keys(g.byId).map(function(id) { return g.byId[id]; });
                    g.machines.forEach(function(m) { m.runs.sort(newestFirst); });
                    g.machines.sort(function(a, b) { return b.newest - a.newest; });
                    if (g.machines.length === 1) {
                        g.machine_id = g.machines[0].machine_id;
                    } else {
                        g.sections = g.machines;
                    }
                    delete g.byId;
                }
            });
            if (byMonth) {
                groups.sort(function(a, b) { return a.key < b.key ? 1 : -1; });
            } else {
                groups.sort(function(a, b) {
                    return a.key.localeCompare(b.key, undefined, {numeric: true});
                });
            }
            state.groups = groups;
        }

        var service = {
            humanBytes: humanBytes,
            runDate: runDate,
            day: day,
            isDeleted: isDeleted,
            regroup: regroup,

            /** Load one folder's summary; keeps grouping and search across folders. */
            load: function($scope, root) {
                var previous = $scope.fb;
                var state = freshState(root || (previous && previous.root));
                if (previous) {
                    state.groupBy = previous.groupBy;
                    state.search = previous.search;
                    state.showDeleted = previous.showDeleted;
                }
                $scope.fb = state;

                return $http.get('/browse/' + state.root).then(function(response) {
                    var data = response.data || {};
                    if (data.error) {
                        state.error = data.error;
                    } else {
                        state.data = data;
                        state.age.days = data.default_days;
                        regroup(state);
                    }
                }, function() {
                    state.error = 'The node did not answer.';
                }).finally(function() {
                    state.loading = false;
                });
            },

            toggleGroup: function(state, group) {
                state.open[group.key] = !state.open[group.key];
            },

            /** Expand a run and fetch its files the first time. */
            toggleRun: function(state, run) {
                var rel = run.rel_dir;
                state.expanded[rel] = !state.expanded[rel];
                if (!state.expanded[rel] || state.runFiles[rel]) { return; }

                var entry = state.runFiles[rel] = {loading: true, files: []};
                $http.get('/browse/' + state.root + '/run', {params: {rel_dir: rel}})
                    .then(function(response) {
                        var data = response.data || {};
                        var files = entry.files = data.files || [];
                        var ofKind = function(kinds) {
                            return files.filter(function(f) { return kinds.indexOf(f.kind) !== -1; });
                        };
                        // Merged video first, the chunks it already holds folded into
                        // one line, then the rest; copies that never finished last.
                        entry.videos = ofKind(['video']);
                        entry.mergedChunks = ofKind(['merged_chunk']);
                        entry.mergedBytes = entry.mergedChunks.reduce(function(t, f) {
                            return t + (f.size || 0);
                        }, 0);
                        entry.rest = ofKind(['chunk', 'other', undefined]);
                        entry.partials = ofKind(['partial']);
                        entry.record = data.record;
                        entry.error = data.error || null;
                    }, function() {
                        entry.error = 'The node did not answer.';
                    }).finally(function() {
                        entry.loading = false;
                    });
            },

            /** Tick or untick every run of a section that can still be deleted. */
            selectGroup: function(state, group, value) {
                group.runs.forEach(function(run) {
                    if (!isDeleted(run)) { state.selected[run.rel_dir] = value; }
                });
            },

            groupAllSelected: function(state, group) {
                var live = group.runs.filter(function(r) { return !isDeleted(r); });
                return live.length > 0 && live.every(function(r) {
                    return state.selected[r.rel_dir];
                });
            },

            selectedRuns: function(state) {
                return (state.data.runs || []).filter(function(run) {
                    return state.selected[run.rel_dir];
                });
            },

            selectedBytes: function(state) {
                return service.selectedRuns(state).reduce(function(total, run) {
                    return total + (run.size_bytes || 0);
                }, 0);
            },

            clearSelection: function(state) { state.selected = {}; },

            /** Ask the node what deleting by age would remove (changes nothing). */
            checkAge: function(state) {
                state.age.checking = true;
                state.age.report = null;
                state.result = null;
                return $http.post('/browse/' + state.root + '/prune',
                                  {older_than_days: state.age.days, dry_run: true})
                    .then(function(response) {
                        state.age.report = response.data || {};
                    }, function() {
                        state.age.report = {error: 'The node did not answer.'};
                    }).finally(function() {
                        state.age.checking = false;
                    });
            },

            /** Describe what is about to go, for the confirmation dialog. */
            askConfirm: function(state, kind) {
                if (kind === 'age') {
                    var summary = (state.age.report || {}).summary || {};
                    state.confirm = {
                        kind: 'age',
                        runs: summary.runs || 0,
                        bytes: summary.bytes || 0,
                        what: 'runs with no new data for more than ' +
                              state.age.report.older_than_days + ' days'
                    };
                } else {
                    state.confirm = {
                        kind: 'selected',
                        runs: service.selectedRuns(state).length,
                        bytes: service.selectedBytes(state),
                        what: 'the selected runs'
                    };
                }
            },

            /** Delete what the confirmation described, then reload the folder. */
            confirmDelete: function($scope) {
                var state = $scope.fb;
                var body = state.confirm.kind === 'age'
                    ? {older_than_days: state.age.report.older_than_days}
                    : {rel_dirs: service.selectedRuns(state).map(function(r) { return r.rel_dir; })};
                state.working = true;

                return $http.post('/browse/' + state.root + '/prune', body, {timeout: 600000})
                    .then(function(response) {
                        var result = response.data || {};
                        return service.load($scope, state.root).then(function() {
                            $scope.fb.result = result;
                        });
                    }, function() {
                        state.working = false;
                        state.result = {error: 'The node did not answer; reload to see what was deleted.'};
                    });
            },

            selectedOther: function(state) {
                return Object.keys(state.otherSelected).filter(function(p) {
                    return state.otherSelected[p];
                });
            },

            removeOther: function($scope) {
                var state = $scope.fb;
                var paths = service.selectedOther(state);
                if (!paths.length) { return; }
                return $http.post('/browse/' + state.root + '/remove_other', {paths: paths})
                    .then(function(response) {
                        var result = response.data || {};
                        return service.load($scope, state.root).then(function() {
                            $scope.fb.result = result;
                        });
                    });
            },

            /** Save the age in the box as the node-wide default (admins). */
            saveDefault: function(state) {
                return $http.post('/browse/retention', {days: state.age.days})
                    .then(function(response) {
                        var data = response.data || {};
                        if (data.error) {
                            state.result = {error: data.error};
                        } else {
                            state.data.default_days = data.days;
                        }
                    });
            }
        };

        return service;
    });
})();
