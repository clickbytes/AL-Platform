package dev.al.lab;

import android.app.Activity;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public final class InboxActivity extends Activity {
    private static final int PAPER = Color.rgb(247, 249, 253);
    private static final int INK = Color.rgb(20, 33, 54);
    private static final int ACCENT = Color.rgb(28, 73, 135);
    private static final int MAX_PAGES = 8;
    private static final String TICKET = "ticket";
    private static final String ENDPOINT = "endpoint";

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final SharedPreferences.OnSharedPreferenceChangeListener cacheChanged = (preferences, key) -> {
        if (InboxStore.CACHE.equals(key) && this.configured) {
            showSaved(this.label);
        }
    };
    private SharedPreferences preferences;
    private InboxStore store;
    private LabApi api;
    private boolean configured;
    private boolean syncing;
    private String label = "Ready";
    private TextView status;
    private TextView cursor;
    private TextView count;
    private TextView messages;
    private Button sync;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        createContent();
        String scope = LabApi.deploymentStore("inbox-lab");
        boolean jobView = getIntent().getBooleanExtra("jobView", false);
        if (jobView) {
            SharedPreferences job = getSharedPreferences(LabApi.deploymentStore("lab"), MODE_PRIVATE);
            String ticket = getIntent().getStringExtra(TICKET);
            if (ticket == null || !ticket.equals(job.getString(TICKET, null)) || job.getBoolean("denied", false)) {
                show("Access denied", false);
                return;
            }
            scope = "inbox-job-" + LabApi.scopeKey(LabApi.DEFAULT_ENDPOINT, ticket);
        }
        preferences = getSharedPreferences(scope, MODE_PRIVATE);
        store = new InboxStore(preferences);
        String ticket = preferences.getString(TICKET, null);
        String endpoint = preferences.getString(ENDPOINT, LabApi.DEFAULT_ENDPOINT);
        boolean firstLaunch = ticket == null;
        if (firstLaunch) {
            ticket = getIntent().getStringExtra(TICKET);
            String configured = getIntent().getStringExtra(ENDPOINT);
            if (!jobView && configured != null) {
                endpoint = configured;
            }
        }
        if (ticket == null || !ticket.matches("[0-9a-fA-F]{32}")) {
            show("Start the lab with a valid ticket.", false);
            return;
        }
        try {
            api = new LabApi(ticket, endpoint);
            if (firstLaunch && !preferences.edit().putString(TICKET, ticket)
                    .putString(ENDPOINT, endpoint).commit()) {
                show("Inbox unavailable", false);
                return;
            }
            configured = true;
            preferences.registerOnSharedPreferenceChangeListener(cacheChanged);
            showSaved("Ready");
        } catch (IllegalArgumentException ex) {
            show("Inbox unavailable", false);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (configured) {
            showSaved(label);
        }
    }

    @Override
    protected void onDestroy() {
        if (preferences != null) {
            preferences.unregisterOnSharedPreferenceChangeListener(cacheChanged);
        }
        worker.shutdownNow();
        if (api != null) {
            api.close();
        }
        super.onDestroy();
    }

    private void syncInbox() {
        syncing = true;
        showSaved("Syncing");
        worker.execute(() -> {
            InboxStore.Snapshot current = null;
            String result = "More events available";
            try {
                current = store.begin();
                for (int page = 0; page < MAX_PAGES; page++) {
                    if (Thread.currentThread().isInterrupted()) {
                        return;
                    }
                    JSONObject response = api.inbox(current.cursor(), current.grantStart());
                    InboxStore.SavedPage accepted = store.savePage(current, response);
                    current = accepted.snapshot();
                    if (accepted.caughtUp()) {
                        result = "Up to date";
                        break;
                    }
                }
                if (current.pending()) {
                    store.finish(current);
                }
            } catch (LabApi.AccessDenied ex) {
                store.deny();
                result = "Access denied";
            } catch (LabApi.InboxGap ex) {
                result = settle(current, "Inbox gap");
            } catch (IOException | JSONException ex) {
                result = settle(current, "Inbox unavailable");
            } finally {
                if (current != null) {
                    store.release();
                }
            }
            String completed = result;
            runOnUiThread(() -> {
                if (!isDestroyed()) {
                    syncing = false;
                    showSaved(completed);
                }
            });
        });
    }

    private String settle(InboxStore.Snapshot current, String result) {
        if (current != null && current.pending()) {
            try {
                store.finish(current);
            } catch (IOException | JSONException ex) {
                return "Inbox unavailable";
            }
        }
        return result;
    }

    private void showSaved(String result) {
        label = result;
        try {
            InboxStore.Snapshot latest = store.read();
            String visible = latest.denied() && !syncing ? "Access denied" : result;
            if (latest.pending() && !syncing) {
                visible = "Inbox unavailable";
            }
            show(visible, !syncing, latest);
        } catch (JSONException ex) {
            show("Inbox unavailable", !syncing);
        }
    }

    private void show(String label, boolean enabled) {
        show(label, enabled, InboxStore.Snapshot.empty(false));
    }

    private void show(String label, boolean enabled, InboxStore.Snapshot snapshot) {
        status.setText(label);
        cursor.setText("Cursor " + snapshot.cursor());
        JSONArray entries = snapshot.entries();
        count.setText("Events " + entries.length());
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < entries.length(); i++) {
            JSONObject item = entries.optJSONObject(i);
            if (i > 0) {
                text.append('\n');
            }
            text.append(item.optLong("sequence")).append(". ")
                    .append(item.optString("message").replace('\n', ' ').replace('\r', ' '));
        }
        messages.setText(text);
        sync.setEnabled(enabled);
    }

    private void createContent() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(PAPER);
        root.setOnApplyWindowInsetsListener((view, window) -> {
            Insets insets = window.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(insets.left + dp(24), insets.top + dp(22),
                    insets.right + dp(24), insets.bottom + dp(12));
            return WindowInsets.CONSUMED;
        });

        TextView heading = text(30);
        heading.setText("Inbox");
        heading.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        heading.setAccessibilityHeading(true);
        root.addView(heading);
        status = text(17);
        status.setTextColor(ACCENT);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(status);
        cursor = text(15);
        root.addView(cursor);
        count = text(15);
        root.addView(count);
        sync = new Button(this);
        sync.setText("Sync");
        sync.setAllCaps(false);
        sync.setTextColor(Color.WHITE);
        sync.setBackgroundTintList(ColorStateList.valueOf(ACCENT));
        sync.setOnClickListener(v -> syncInbox());
        root.addView(sync, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(54)));

        ScrollView scroll = new ScrollView(this);
        messages = text(16);
        messages.setTextIsSelectable(true);
        messages.setLineSpacing(dp(2), 1f);
        scroll.addView(messages);
        root.addView(scroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);
        int lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        getWindow().getInsetsController().setSystemBarsAppearance(lightBars, lightBars);
    }

    private TextView text(int size) {
        TextView view = new TextView(this);
        view.setTextSize(size);
        view.setTextColor(INK);
        return view;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
