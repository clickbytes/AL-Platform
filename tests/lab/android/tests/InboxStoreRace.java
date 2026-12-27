package dev.al.lab;

import android.content.SharedPreferences;

import java.lang.reflect.Proxy;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Runs InboxStore on a JVM with a controllable SharedPreferences disk. */
public final class InboxStoreRace {
    public static void main(String[] args) throws Exception {
        raceAgainstDenial();
        rejectInvalidScope();
        surviveFailedDenial(1);
        surviveFailedDenial(2);
        independentPreferences();
        changedGrantReplacesCache();
        failedBoundaryCannotRestoreOldGrant();
        System.out.println("PASS stale and current pages rejected after denial; new approved sync starts empty");
        System.out.println("PASS project mismatch, incomplete scope and duplicate identity rejected");
        System.out.println("PASS failed denial commit is purged; double write failure stays hidden after restart");
        System.out.println("PASS store-specific writers and denial; grant change starts from an empty authorized boundary");
    }

    private static void independentPreferences() throws Exception {
        FakePreferences disk = new FakePreferences();
        InboxStore left = new InboxStore(disk.preferences());
        InboxStore same = new InboxStore(disk.preferences());
        InboxStore right = new InboxStore(new FakePreferences().preferences());
        left.begin();
        try {
            expect(InboxStore.StateChanged.class, same::begin);
            InboxStore.Snapshot pending = right.begin();
            try {
                same.deny();
                require(left.read().denied());
                require(right.savePage(pending, page(0, 1, entry("alpha", 1))).caughtUp());
                require(!right.read().denied() && right.read().cursor() == 1);
            } finally {
                right.release();
            }
        } finally {
            left.release();
        }
    }

    private static void changedGrantReplacesCache() throws Exception {
        FakePreferences disk = new FakePreferences();
        InboxStore store = new InboxStore(disk.preferences());
        try {
            store.savePage(store.begin(), page(0, 1, entry("alpha", 1)));
        } finally {
            store.release();
        }
        try {
            var old = store.begin();
            JSONObject boundary = new JSONObject().put("project", "alpha").put("grantStart", 1);
            expect(JSONException.class, () -> store.savePage(old,
                    new JSONObject(boundary.toString()).put("entries", new JSONArray())));
            var start = store.savePage(old, boundary);
            require(!start.caughtUp() && start.snapshot().entries().length() == 0);
            require(start.snapshot().cursor() == 1 && start.snapshot().grantStart() == 1);
            var saved = store.savePage(start.snapshot(), page(1, 2, entry("alpha", 2)));
            require(saved.caughtUp() && saved.snapshot().entries().length() == 1);
        } finally {
            store.release();
        }
        var reopened = new InboxStore(disk.reopen().preferences()).read();
        require(reopened.grantStart() == 1 && reopened.cursor() == 2 && reopened.entries().length() == 1);
        require(reopened.entries().getJSONObject(0).getLong("sequence") == 2);
    }

    private static void failedBoundaryCannotRestoreOldGrant() throws Exception {
        FakePreferences disk = new FakePreferences();
        InboxStore store = new InboxStore(disk.preferences());
        try {
            store.savePage(store.begin(), page(0, 1, entry("alpha", 1)));
        } finally {
            store.release();
        }
        try {
            var old = store.begin();
            disk.failedCommits = 3;
            expect(java.io.IOException.class, () -> store.savePage(old,
                    new JSONObject().put("project", "alpha").put("grantStart", 1)));
            expect(InboxStore.StateChanged.class, () -> store.finish(old));
            require(store.read().denied() && store.read().entries().length() == 0);
        } finally {
            store.release();
        }
        var reopened = new InboxStore(disk.reopen().preferences()).read();
        require(reopened.pending() && reopened.entries().length() == 0);
    }

    private static void raceAgainstDenial() throws Exception {
        FakePreferences disk = new FakePreferences();
        InboxStore first = new InboxStore(disk.preferences());
        InboxStore second = new InboxStore(disk.preferences());
        InboxStore.Snapshot stale = first.begin();
        InboxStore.Snapshot current = first.savePage(stale, page(0, 3, entry("alpha", 1))).snapshot();
        var pool = Executors.newFixedThreadPool(2);
        try {
            CountDownLatch waiting = new CountDownLatch(2);
            CountDownLatch arrive = new CountDownLatch(1);
            var staleResult = pool.submit(() -> {
                waiting.countDown();
                require(arrive.await(2, TimeUnit.SECONDS));
                expect(InboxStore.StateChanged.class, () -> first.savePage(stale, page(0, 3, entry("alpha", 1))));
                return true;
            });
            var currentResult = pool.submit(() -> {
                waiting.countDown();
                require(arrive.await(2, TimeUnit.SECONDS));
                expect(InboxStore.StateChanged.class, () -> second.savePage(current, page(1, 3, entry("alpha", 2))));
                return true;
            });
            require(waiting.await(2, TimeUnit.SECONDS));
            second.deny();
            arrive.countDown();
            require(staleResult.get(2, TimeUnit.SECONDS) && currentResult.get(2, TimeUnit.SECONDS));
            require(first.read().denied() && first.read().entries().length() == 0);
        } finally {
            pool.shutdownNow();
            first.release();
        }
        InboxStore.Snapshot reauthorized = second.begin();
        try {
            require(reauthorized.cursor() == 0);
            require(second.savePage(reauthorized, page(0, 1, entry("alpha", 1))).caughtUp());
            require(first.read().cursor() == 1 && !first.read().denied());
        } finally {
            second.release();
        }
    }

    private static void rejectInvalidScope() throws Exception {
        InboxStore store = new InboxStore(new FakePreferences().preferences());
        InboxStore.Snapshot pending = store.begin();
        try {
            expect(JSONException.class, () -> store.savePage(pending, page(0, 1, entry("beta", 1))));
            JSONObject withoutSource = entry("alpha", 1);
            withoutSource.remove("source");
            expect(JSONException.class, () -> store.savePage(pending, page(0, 1, withoutSource)));
            InboxStore.Snapshot first = store.savePage(pending, page(0, 2, entry("alpha", 1))).snapshot();
            JSONObject repeatedScope = entry("alpha", 1).put("sequence", 2);
            expect(JSONException.class, () -> store.savePage(first, page(1, 2, repeatedScope)));
            require(store.savePage(first, page(1, 2, entry("alpha", 2))).caughtUp());
            require(store.read().cursor() == 2 && store.read().entries().length() == 2);
        } finally {
            store.release();
        }
    }

    private static void surviveFailedDenial(int failures) throws Exception {
        FakePreferences disk = new FakePreferences();
        InboxStore store = new InboxStore(disk.preferences());
        InboxStore.Snapshot first = store.begin();
        try {
            store.savePage(first, page(0, 1, entry("alpha", 1)));
        } finally {
            store.release();
        }
        InboxStore.Snapshot inFlight = store.begin();
        try {
            disk.failedCommits = failures;
            store.deny();
            require(store.read().denied());
            expect(InboxStore.StateChanged.class, () -> store.savePage(inFlight, page(1, 2, entry("alpha", 2))));
        } finally {
            store.release();
        }

        // Simulate process death: reload only durable values, without in-process denial.
        InboxStore.Snapshot reopened = new InboxStore(disk.reopen().preferences()).read();
        require(reopened.cursor() == 0 && reopened.entries().length() == 0);
        require(failures == 1 ? reopened.denied() : reopened.pending());
    }

    private static JSONObject page(long after, long head, JSONObject entry) {
        return new JSONObject().put("project", "alpha").put("head", head)
                .put("after", after).put("next", after + 1).put("entries", new JSONArray().put(entry));
    }

    private static JSONObject entry(String project, long sequence) {
        return new JSONObject().put("project", project).put("source", "fixture")
                .put("attempt", "run-" + sequence).put("event", "completed")
                .put("sequence", sequence).put("message", "Fixture " + sequence);
    }

    private static void require(boolean expected) {
        if (!expected) {
            throw new AssertionError("Inbox invariant did not hold");
        }
    }

    private static void expect(Class<? extends Exception> expected, CheckedAction action) throws Exception {
        try {
            action.run();
        } catch (Exception ex) {
            if (expected.isInstance(ex)) {
                return;
            }
            throw ex;
        }
        throw new AssertionError("Expected " + expected.getSimpleName());
    }

    @FunctionalInterface
    private interface CheckedAction {
        void run() throws Exception;
    }

    private static final class FakePreferences {
        private final Map<String, Object> durable = new HashMap<>();
        private final Map<String, Object> memory = new HashMap<>();
        private final SharedPreferences preferences = createPreferences();
        private int failedCommits;

        FakePreferences reopen() {
            FakePreferences next = new FakePreferences();
            next.durable.putAll(durable);
            next.memory.putAll(durable);
            return next;
        }

        SharedPreferences preferences() {
            return preferences;
        }

        private SharedPreferences createPreferences() {
            return (SharedPreferences) Proxy.newProxyInstance(getClass().getClassLoader(),
                    new Class<?>[] {SharedPreferences.class}, (proxy, method, args) -> switch (method.getName()) {
                        case "hashCode" -> System.identityHashCode(proxy);
                        case "equals" -> proxy == args[0];
                        case "getString", "getBoolean" -> memory.getOrDefault(args[0], args[1]);
                        case "edit" -> editor();
                        default -> throw new UnsupportedOperationException(method.getName());
                    });
        }

        private SharedPreferences.Editor editor() {
            Map<String, Object> staged = new HashMap<>();
            return (SharedPreferences.Editor) Proxy.newProxyInstance(getClass().getClassLoader(),
                    new Class<?>[] {SharedPreferences.Editor.class}, (proxy, method, args) -> {
                        switch (method.getName()) {
                            case "putString", "putBoolean" -> staged.put((String) args[0], args[1]);
                            case "remove" -> staged.put((String) args[0], null);
                            case "commit" -> {
                                staged.forEach((key, value) -> {
                                    if (value == null) {
                                        memory.remove(key);
                                    } else {
                                        memory.put(key, value);
                                    }
                                });
                                if (failedCommits > 0) {
                                    failedCommits--;
                                    return false;
                                }
                                durable.clear();
                                durable.putAll(memory);
                                return true;
                            }
                            default -> throw new UnsupportedOperationException(method.getName());
                        }
                        return proxy;
                    });
        }
    }
}
