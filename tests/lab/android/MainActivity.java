package dev.al.lab;

import android.Manifest;
import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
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

import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.json.JSONException;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final int PAPER = Color.rgb(247, 249, 253);
    private static final int INK = Color.rgb(20, 33, 54);
    private static final int MUTED = Color.rgb(60, 76, 100);
    private static final int ACCENT = Color.rgb(28, 73, 135);
    private static final String CHANNEL = "job-alerts";
    private static final String OPEN_JOB = "dev.al.lab.OPEN_JOB";
    private static final String TICKET = "ticket";
    private static final String SAVED_BINDING = "binding";
    private static final String NOTICE_TOKEN = "notice-token";

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private SharedPreferences state;
    private LabApi api;
    private LabApi.Binding binding;
    private LinearLayout content;
    private boolean details;
    private boolean watching;
    private boolean refreshOnResume;
    private int request;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        createContent();
        state = getSharedPreferences(LabApi.deploymentStore("lab"), MODE_PRIVATE);
        if (state.getBoolean("denied", false)) {
            screen("AL Lab", "Access denied", null, null);
            return;
        }
        String ticket = state.getString(TICKET, null);
        if (ticket == null) {
            ticket = getIntent().getStringExtra(TICKET);
            if (ticket == null || !ticket.matches("[0-9a-fA-F]{32}")) {
                screen("AL Lab", "Start the lab with a valid ticket.", null, null);
                return;
            }
            if (!state.edit().putString(TICKET, ticket)
                    .putBoolean("projectInbox", getIntent().getBooleanExtra("projectInbox", false)).commit()) {
                screen("AL Lab", "The lab ticket could not be saved.", null, null);
                return;
            }
        } else if (getIntent().hasExtra("projectInbox") && ticket.equals(getIntent().getStringExtra(TICKET))) {
            state.edit().putBoolean("projectInbox", getIntent().getBooleanExtra("projectInbox", false)).apply();
        }
        api = new LabApi(ticket);
        String saved = state.getString(SAVED_BINDING, null);
        if (saved == null) {
            loadTarget();
            return;
        }
        try {
            binding = LabApi.Binding.fromJson(new JSONObject(saved));
        } catch (JSONException ex) {
            screen("AL Lab", "The saved attempt could not be read.", null, null);
            return;
        }
        details = isNoticeTap(getIntent());
        refreshOnResume = true;
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (refreshOnResume) {
            refreshOnResume = false;
            refresh();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (binding != null && state.contains(SAVED_BINDING)) {
            boolean tapped = isNoticeTap(intent);
            if (tapped || !watching) {
                details = tapped;
                refresh();
            }
        }
    }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        if (api != null) {
            api.close();
        }
        super.onDestroy();
    }

    private void loadTarget() {
        screen("Test run", "Getting the lab target…", null, null);
        run(() -> {
            LabApi.Binding target = api.target();
            return () -> {
                binding = target;
                screen("Test run", "Ready to run", "Run tests", this::submit);
            };
        }, () -> screen("Test run", "The lab target is unavailable.", "Try again", this::loadTarget));
    }

    private void submit() {
        if (state.contains(SAVED_BINDING)) {
            refresh();
            return;
        }
        LabApi.Binding selected = binding;
        try {
            if (!state.edit().putString(SAVED_BINDING, selected.toJson().toString()).commit()) {
                screen("Test run", "The attempt could not be saved.", null, null);
                return;
            }
        } catch (JSONException ex) {
            screen("Test run", "The attempt could not be saved.", null, null);
            return;
        }
        screen("Test run", "Submitting the saved attempt…", null, null);
        run(() -> {
            api.submit(selected);
            return this::refresh;
        }, this::showNoReply);
    }

    private void showNoReply() {
        screen("Test run", "No reply received", null, null);
        LinearLayout row = new LinearLayout(this);
        LinearLayout.LayoutParams rowLayout = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        rowLayout.topMargin = dp(18);
        content.addView(row, rowLayout);
        row.addView(button("Check status", this::refresh), new LinearLayout.LayoutParams(0, dp(54), 1));
        LinearLayout.LayoutParams watchLayout = new LinearLayout.LayoutParams(0, dp(54), 1);
        watchLayout.setMarginStart(dp(8));
        row.addView(button("Notify when done", this::watch), watchLayout);
    }

    private void refresh() {
        readStatus(false);
    }

    private void watch() {
        readStatus(true);
    }

    private void readStatus(boolean waitForCompletion) {
        watching = waitForCompletion;
        String title = details ? "Job details" : "Test run";
        status(title, waitForCompletion ? "Watching" : "Verifying access…");
        LabApi.Binding selected = binding;
        run(() -> {
            LabApi.Job job = waitForCompletion ? api.completion(selected) : api.status(selected);
            return () -> {
                watching = false;
                String label = job.label();
                boolean failed = job.status().equals("failed");
                String notice = failed ? notifyFailure(selected) : null;
                screen(title, label, null, null);
                if ((details || failed) && job.exitCode() != null) {
                    text("Exit code " + job.exitCode(), 17, INK, true, 14);
                }
                if (notice != null) {
                    text(notice, 15, MUTED, false, 8);
                }
                action("Check status", this::refresh);
                if (state.getBoolean("projectInbox", false)) {
                    action("Project inbox", this::openProjectInbox);
                }
            };
        }, () -> {
            watching = false;
            if (waitForCompletion) {
                showNoReply();
            } else {
                status(title, "The saved attempt could not be verified.");
                action("Check status", this::refresh);
            }
        });
    }

    private void openProjectInbox() {
        // Back navigation can preview this activity before onResume runs.
        status("AL Lab", "Verifying access…");
        refreshOnResume = true;
        startActivity(new Intent(this, InboxActivity.class)
                .putExtra("jobView", true).putExtra(TICKET, state.getString(TICKET, null)));
    }

    private boolean isNoticeTap(Intent intent) {
        String token = state.getString(NOTICE_TOKEN, null);
        return OPEN_JOB.equals(intent.getAction())
                && binding.operationId().equals(intent.getStringExtra("operationId"))
                && token != null && token.equals(intent.getStringExtra(NOTICE_TOKEN));
    }

    private String notifyFailure(LabApi.Binding failed) {
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return "Notifications off";
        }
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (!manager.areNotificationsEnabled()) {
            return "Notifications off";
        }
        NotificationChannel channel = manager.getNotificationChannel(CHANNEL);
        if (channel == null) {
            channel = new NotificationChannel(CHANNEL, "Job alerts", NotificationManager.IMPORTANCE_DEFAULT);
            manager.createNotificationChannel(channel);
        }
        if (channel.getImportance() == NotificationManager.IMPORTANCE_NONE) {
            return "Notifications off";
        }
        if (state.getBoolean("posted", false)) {
            return null;
        }
        String token = state.getString(NOTICE_TOKEN, null);
        if (token == null) {
            token = UUID.randomUUID().toString();
            if (!state.edit().putString(NOTICE_TOKEN, token).commit()) {
                return "Could not save the alert";
            }
        } else if (manager.getActiveNotifications().length != 0) {
            // The previous process posted but did not record its return.
            state.edit().putBoolean("posted", true).apply();
            return null;
        }
        Intent tap = new Intent(this, MainActivity.class)
                .setAction(OPEN_JOB)
                .putExtra("operationId", failed.operationId())
                .putExtra(NOTICE_TOKEN, token);
        PendingIntent open = PendingIntent.getActivity(this, 1, tap, PendingIntent.FLAG_IMMUTABLE);
        manager.notify(1, new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_error)
                .setContentTitle("AL Lab")
                .setContentText("A project needs attention")
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setContentIntent(open)
                .setAutoCancel(true)
                .setOnlyAlertOnce(true)
                .build());
        return state.edit().putBoolean("posted", true).commit() ? null : "Alert state unavailable";
    }

    private void denyAccess() {
        binding = null;
        details = false;
        watching = false;
        state.edit().clear().putBoolean("denied", true).commit();
        getSystemService(NotificationManager.class).cancelAll();
        screen("AL Lab", "Access denied", null, null);
    }

    private void createContent() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(PAPER);
        scroll.setFillViewport(true);
        scroll.setOnApplyWindowInsetsListener((view, windowInsets) -> {
            Insets insets = windowInsets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(insets.left, insets.top, insets.right, insets.bottom);
            return WindowInsets.CONSUMED;
        });
        content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(24), dp(28), dp(24), dp(20));
        scroll.addView(content);
        setContentView(scroll);
        int lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        getWindow().getInsetsController().setSystemBarsAppearance(lightBars, lightBars);
    }

    private void status(String title, String message) {
        content.removeAllViews();
        text(title, 30, INK, true, 0).setAccessibilityHeading(true);
        text(message, 18, ACCENT, true, 8).setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
    }

    private void screen(String title, String message, String action, Runnable command) {
        status(title, message);
        if (binding != null) {
            field("Project", binding.project(), false);
            field("Machine", binding.machine(), false);
            field("Operation ID", binding.operationId(), true);
            field("Git SHA", binding.sha(), true);
        }
        if (action != null) {
            action(action, command);
        }
    }

    private void action(String label, Runnable command) {
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(54));
        layout.topMargin = dp(18);
        content.addView(button(label, command), layout);
    }

    private Button button(String label, Runnable command) {
        Button button = new Button(this);
        button.setText(label);
        button.setAllCaps(false);
        button.setTextColor(Color.WHITE);
        button.setBackgroundTintList(ColorStateList.valueOf(ACCENT));
        button.setOnClickListener(v -> command.run());
        return button;
    }

    private void field(String label, String value, boolean identifier) {
        text(label, 13, MUTED, true, 13);
        TextView valueView = text(value, identifier ? 14 : 16, INK, false, 2);
        if (identifier) {
            valueView.setTypeface(Typeface.MONOSPACE);
        }
        valueView.setTextIsSelectable(true);
    }

    private TextView text(String value, int sizeSp, int color, boolean bold, int topDp) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextColor(color);
        view.setTextSize(sizeSp);
        if (bold) {
            view.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        }
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        layout.topMargin = dp(topDp);
        content.addView(view, layout);
        return view;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void run(LabRequest job, Runnable onError) {
        int revision = ++request;
        worker.execute(() -> {
            Runnable result;
            try {
                result = job.execute();
            } catch (LabApi.AccessDenied denied) {
                result = this::denyAccess;
            } catch (java.io.IOException | JSONException ex) {
                result = onError;
            }
            Runnable update = result;
            runOnUiThread(() -> {
                if (!isDestroyed() && request == revision) {
                    update.run();
                }
            });
        });
    }

    @FunctionalInterface
    private interface LabRequest {
        Runnable execute() throws java.io.IOException, JSONException;
    }
}
