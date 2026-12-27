package dev.al.lab;

import android.content.SharedPreferences;

import java.io.IOException;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.WeakHashMap;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

final class InboxStore {
    private static final int PAGE_SIZE = 8;
    static final String CACHE = "cache";
    private static final String REVOKED = "revoked";
    private static final WeakHashMap<SharedPreferences, Coordination> STORES = new WeakHashMap<>();
    private static final class Coordination {
        boolean syncActive;
        boolean deniedInProcess;
        String activeVersion;
    }

    private final Coordination coordination;
    private final SharedPreferences preferences;

    static final class StateChanged extends IOException {}

    record Snapshot(String project, long cursor, long grantStart, JSONArray entries, boolean denied,
                    String version, boolean pending) {
        static Snapshot empty(boolean denied) {
            return new Snapshot(null, 0, 0, new JSONArray(), denied, "", false);
        }

        Snapshot nextVersion(boolean pending) {
            return new Snapshot(project, cursor, grantStart, entries, denied, UUID.randomUUID().toString(), pending);
        }
    }

    record SavedPage(Snapshot snapshot, boolean caughtUp) {}
    private record Scope(String project, String source, String attempt, String event) {}

    InboxStore(SharedPreferences preferences) {
        this.preferences = preferences;
        synchronized (STORES) {
            coordination = STORES.computeIfAbsent(preferences, unused -> new Coordination());
        }
    }

    Snapshot read() throws JSONException {
        synchronized (coordination) {
            if (coordination.deniedInProcess) {
                return Snapshot.empty(true);
            }
            Snapshot saved = readRaw();
            if (saved.denied()) {
                return Snapshot.empty(true);
            }
            if (saved.pending()) {
                return new Snapshot(null, 0, 0, new JSONArray(), false, saved.version(), true);
            }
            return saved;
        }
    }

    private Snapshot readRaw() throws JSONException {
        String cached = preferences.getString(CACHE, null);
        if (cached == null) {
            return Snapshot.empty(preferences.getBoolean(REVOKED, false));
        }
        JSONObject data = new JSONObject(cached);
        return new Snapshot(data.isNull("project") ? null : data.getString("project"),
                counter(data, "cursor"), data.has("grantStart") ? counter(data, "grantStart") : 0,
                data.getJSONArray("entries"), data.getBoolean("denied"),
                data.optString("version", ""), data.optBoolean("pending", false));
    }

    Snapshot begin() throws IOException, JSONException {
        synchronized (coordination) {
            if (coordination.syncActive) {
                throw new StateChanged();
            }
            Snapshot before = readRaw();
            if (coordination.deniedInProcess || before.pending()) {
                before = Snapshot.empty(coordination.deniedInProcess || before.denied());
            }
            Snapshot pending = before.nextVersion(true);
            // Persist a guard before requesting data so a failed revoke write cannot
            // make unverified messages visible after process death.
            persist(pending);
            coordination.syncActive = true;
            coordination.activeVersion = pending.version();
            return pending;
        }
    }

    void release() {
        synchronized (coordination) {
            coordination.syncActive = false;
            coordination.activeVersion = null;
        }
    }

    SavedPage savePage(Snapshot prior, JSONObject page) throws IOException, JSONException {
        synchronized (coordination) {
            Snapshot current = requireCurrent(prior);
            return applyPage(current, page);
        }
    }

    private SavedPage applyPage(Snapshot prior, JSONObject page) throws IOException, JSONException {
        String project = identifier(page, "project");
        if (prior.project() != null && !prior.project().equals(project)) {
            throw new JSONException("Inbox project changed");
        }
        if (page.has("grantStart")) {
            long start = counter(page, "grantStart");
            if (page.length() != 2 || start == prior.grantStart()) {
                throw new JSONException("Invalid inbox grant boundary");
            }
            try {
                return saveProgress(new Snapshot(project, start, start, new JSONArray(), false, "", true), false);
            } catch (IOException | JSONException ex) {
                // This boundary invalidates the previously cached grant even if its replacement cannot be saved.
                deny();
                throw ex;
            }
        }
        long after = counter(page, "after");
        long next = counter(page, "next");
        long head = counter(page, "head");
        JSONArray incoming = page.getJSONArray("entries");
        int count = incoming.length();
        if (after != prior.cursor() || next < after || next - after != count
                || head < next || count > PAGE_SIZE || (count == 0 && head != next)) {
            throw new JSONException("Inbox page does not match the saved cursor");
        }

        JSONArray combined = new JSONArray(prior.entries().toString());
        Set<Scope> scopes = new HashSet<>();
        for (int index = 0; index < combined.length(); index++) {
            scopes.add(scope(combined.getJSONObject(index)));
        }
        for (int index = 0; index < count; index++) {
            JSONObject item = incoming.getJSONObject(index);
            long sequence = counter(item, "sequence");
            Scope scope = scope(item);
            if (sequence != after + index + 1 || !project.equals(scope.project()) || !scopes.add(scope)) {
                throw new JSONException("Inbox entry scope or sequence does not match");
            }
            combined.put(new JSONObject()
                    .put("sequence", sequence)
                    .put("project", scope.project())
                    .put("source", scope.source())
                    .put("attempt", scope.attempt())
                    .put("event", scope.event())
                    .put("message", string(item, "message")));
        }
        return saveProgress(new Snapshot(project, next, prior.grantStart(), combined, false, "", false), next == head);
    }

    private SavedPage saveProgress(Snapshot snapshot, boolean caughtUp) throws IOException, JSONException {
        Snapshot updated = snapshot.nextVersion(!caughtUp);
        persist(updated);
        coordination.activeVersion = updated.version();
        coordination.deniedInProcess = false;
        return new SavedPage(updated, caughtUp);
    }

    void finish(Snapshot prior) throws IOException, JSONException {
        synchronized (coordination) {
            persist(requireCurrent(prior).nextVersion(false));
        }
    }

    void deny() {
        synchronized (coordination) {
            coordination.deniedInProcess = true;
            coordination.activeVersion = null;
            try {
                persist(Snapshot.empty(true).nextVersion(false));
            } catch (IOException | JSONException ex) {
                preferences.edit().remove(CACHE).putBoolean(REVOKED, true).commit();
            }
        }
    }

    private Snapshot requireCurrent(Snapshot prior) throws IOException, JSONException {
        Snapshot current = readRaw();
        if (!coordination.syncActive || !prior.version().equals(coordination.activeVersion)
                || !current.pending() || !current.version().equals(prior.version())) {
            throw new StateChanged();
        }
        return current;
    }

    private void persist(Snapshot snapshot) throws IOException, JSONException {
        JSONObject value = new JSONObject()
                .put("project", snapshot.project() == null ? JSONObject.NULL : snapshot.project())
                .put("cursor", snapshot.cursor())
                .put("grantStart", snapshot.grantStart())
                .put("entries", snapshot.entries())
                .put("denied", snapshot.denied())
                .put("version", snapshot.version())
                .put("pending", snapshot.pending());
        if (!preferences.edit().putString(CACHE, value.toString()).remove(REVOKED).commit()) {
            throw new IOException("Inbox could not be saved");
        }
    }

    private static long counter(JSONObject object, String field) throws JSONException {
        Object value = object.get(field);
        if ((value instanceof Integer || value instanceof Long) && ((Number) value).longValue() >= 0) {
            return ((Number) value).longValue();
        }
        throw new JSONException("Invalid inbox counter");
    }

    private static String string(JSONObject object, String field) throws JSONException {
        if (object.get(field) instanceof String value && !value.isBlank()) {
            return value;
        }
        throw new JSONException("Invalid inbox text");
    }

    private static String identifier(JSONObject object, String field) throws JSONException {
        String value = string(object, field);
        if (!value.matches("[a-zA-Z0-9][a-zA-Z0-9_-]*")) {
            throw new JSONException("Invalid inbox scope");
        }
        return value;
    }

    private static Scope scope(JSONObject item) throws JSONException {
        return new Scope(identifier(item, "project"), identifier(item, "source"),
                identifier(item, "attempt"), identifier(item, "event"));
    }
}
