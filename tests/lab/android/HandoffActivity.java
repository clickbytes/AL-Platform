package dev.al.lab;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.json.JSONException;
import org.json.JSONObject;

public final class HandoffActivity extends Activity {
    private static final int PAPER = Color.rgb(247, 249, 253);
    private static final int INK = Color.rgb(20, 33, 54);
    private static final int ACCENT = Color.rgb(28, 73, 135);
    private static final String DENIED = "Access denied";
    private static final String UNKNOWN = "Unknown";
    private static final Object SEND_LOCK = new Object();

    private record Selection(String operationId, String project, String role, String sha, String sessionId) {
        static Selection read(Intent intent) {
            return new Selection(extra(intent, "operation", "[0-9a-f]{32}"),
                    label(intent, "project"), label(intent, "role"),
                    extra(intent, "sha", "[0-9a-f]{40}"), label(intent, "session"));
        }

        static Selection read(JSONObject json) throws JSONException {
            return new Selection(field(json, "operationId"), field(json, "project"),
                    field(json, "role"), field(json, "sha"), field(json, "sessionId"));
        }
    }

    private record Result(String status, String note, String answer, boolean storedOperation) {
        static Result message(String status, String note) {
            return new Result(status, note, "", false);
        }
    }

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LabApi api;
    private Selection selection;
    private SharedPreferences sent;
    private TextView target;
    private EditText transcript;
    private TextView status;
    private TextView note;
    private TextView answer;
    private Button send;
    private Button refresh;
    private boolean attempted;
    private boolean busy;
    private boolean denied;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        createContent();
        try {
            String ticket = extra(getIntent(), "ticket", "[0-9a-f]{32}");
            selection = Selection.read(getIntent());
            api = new LabApi(ticket);
        } catch (IllegalArgumentException ex) {
            show(Result.message(DENIED, "Invalid conversation selection"));
            return;
        }

        sent = getSharedPreferences(LabApi.deploymentStore("handoff-lab"), MODE_PRIVATE);
        attempted = sent.getBoolean(selection.operationId(), false);
        target.setText("Project: " + selection.project() + "\nMachine role: " + selection.role()
                + "\nRevision: " + selection.sha() + "\nSession: " + selection.sessionId());
        String draft = getIntent().getStringExtra("transcript");
        if (draft != null) {
            transcript.setText(draft);
        }
        show(Result.message(attempted ? "Pending" : "Ready", ""));
    }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        if (api != null) {
            api.close();
        }
        super.onDestroy();
    }

    private void sendFollowup() {
        if (busy || denied || attempted) {
            return;
        }
        JSONObject body;
        try {
            String text = transcript.getText().toString();
            body = new JSONObject().put("operationId", selection.operationId()).put("text", text);
            if (text.isBlank() || body.toString().getBytes(StandardCharsets.UTF_8).length > 999) {
                show(Result.message(UNKNOWN, "Enter a valid follow-up"));
                return;
            }
        } catch (JSONException ex) {
            show(Result.message(UNKNOWN, "Invalid follow-up"));
            return;
        }
        synchronized (SEND_LOCK) {
            if (sent.getBoolean(selection.operationId(), false)) {
                attempted = true;
                show(Result.message("Pending", "Use Refresh to check the saved operation"));
                return;
            }
            if (!sent.edit().putBoolean(selection.operationId(), true).commit()) {
                show(Result.message(UNKNOWN, "Could not save the operation"));
                return;
            }
            attempted = true;
        }
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(transcript.getWindowToken(), 0);
        request(body);
    }

    private void request(JSONObject body) {
        if (api == null || busy || denied) {
            return;
        }
        show(Result.message("Pending", ""));
        busy = true;
        updateButtons();
        worker.execute(() -> {
            Result result = readResult(body);
            runOnUiThread(() -> {
                if (!isDestroyed() && !isFinishing()) {
                    if (result.storedOperation() && !attempted) {
                        attempted = true;
                        synchronized (SEND_LOCK) {
                            sent.edit().putBoolean(selection.operationId(), true).commit();
                        }
                    }
                    show(result);
                }
            });
        });
    }

    private Result readResult(JSONObject body) {
        try {
            LabApi.FollowupResponse response = api.followup(selection.operationId(), body);
            return switch (response.code()) {
                case 400 -> Result.message(UNKNOWN, "Request rejected");
                case 404 -> Result.message(UNKNOWN, "Operation not found");
                case 409 -> Result.message(UNKNOWN, "Operation conflict");
                case 200, 202 -> checkedResult(response.body());
                default -> Result.message(UNKNOWN, "Unexpected service response");
            };
        } catch (LabApi.AccessDenied ex) {
            return Result.message(DENIED, "");
        } catch (IOException ex) {
            return Result.message("Connection unavailable", attempted ? "Use Refresh to check the operation" : "");
        } catch (JSONException ex) {
            return Result.message(UNKNOWN, "The conversation response could not be verified");
        }
    }

    private Result checkedResult(JSONObject json) throws JSONException {
        if (!selection.equals(Selection.read(json))) {
            throw new JSONException("Follow-up selection mismatch");
        }
        String state = field(json, "status");
        Object value = json.get("response");
        if (state.equals("completed") && value instanceof String label
                && label.matches("[A-Za-z0-9][A-Za-z0-9_-]{0,127}")) {
            return new Result("Completed", "", label, true);
        }
        if (value == JSONObject.NULL && state.equals("pending")) {
            return new Result("Pending", "", "", true);
        }
        if (value == JSONObject.NULL && state.equals("unknown")) {
            return new Result(UNKNOWN, "", "", true);
        }
        if (value == JSONObject.NULL && state.equals("cancelled")) {
            return new Result("Cancelled", "", "", true);
        }
        throw new JSONException("Invalid follow-up status");
    }

    private void show(Result result) {
        busy = false;
        if (result.status().equals(DENIED)) {
            denied = true;
            getIntent().removeExtra("transcript");
            transcript.setText("");
        }
        status.setText(result.status());
        note.setText(result.note());
        note.setVisibility(result.note().isEmpty() ? View.GONE : View.VISIBLE);
        answer.setText(result.answer());
        answer.setVisibility(result.answer().isEmpty() ? View.GONE : View.VISIBLE);
        updateButtons();
    }

    private void updateButtons() {
        boolean available = api != null && !busy && !denied;
        transcript.setEnabled(available && !attempted);
        send.setEnabled(available && !attempted);
        refresh.setEnabled(available);
    }

    private void createContent() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(PAPER);
        scroll.setOnApplyWindowInsetsListener((view, window) -> {
            Insets insets = window.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            view.setPadding(insets.left, insets.top, insets.right, insets.bottom);
            return WindowInsets.CONSUMED;
        });
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(24), dp(20), dp(24), dp(20));
        content.setFocusableInTouchMode(true);
        scroll.addView(content);

        TextView heading = text(28);
        heading.setText("Project conversation");
        heading.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        heading.setAccessibilityHeading(true);
        content.addView(heading);
        target = text(16);
        target.setPadding(0, dp(12), 0, dp(12));
        target.setTextIsSelectable(true);
        content.addView(target);

        transcript = new EditText(this);
        transcript.setHint("Follow-up text");
        transcript.setTextColor(INK);
        transcript.setHintTextColor(INK);
        transcript.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        transcript.setSingleLine(false);
        transcript.setHorizontallyScrolling(false);
        transcript.setMinLines(2);
        transcript.setGravity(Gravity.TOP | Gravity.START);
        transcript.setSaveEnabled(false);
        content.addView(transcript);

        send = button("Send follow-up", this::sendFollowup);
        content.addView(send);
        refresh = button("Refresh", () -> request(null));
        content.addView(refresh);
        status = text(19);
        status.setTextColor(ACCENT);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        content.addView(status);
        note = text(15);
        content.addView(note);
        answer = text(18);
        answer.setTextIsSelectable(true);
        content.addView(answer);

        setContentView(scroll);
        content.requestFocus();
        int lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        getWindow().getInsetsController().setSystemBarsAppearance(lightBars, lightBars);
    }

    private Button button(String text, Runnable click) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextColor(Color.WHITE);
        button.setMinHeight(dp(48));
        button.setBackgroundTintList(ColorStateList.valueOf(ACCENT));
        button.setOnClickListener(v -> click.run());
        return button;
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

    private static String label(Intent intent, String name) {
        return extra(intent, name, "[A-Za-z0-9][A-Za-z0-9_-]{0,127}");
    }

    private static String extra(Intent intent, String name, String pattern) {
        String value = intent.getStringExtra(name);
        if (value == null || !value.matches(pattern)) {
            throw new IllegalArgumentException("Invalid handoff extra");
        }
        return value;
    }

    private static String field(JSONObject json, String name) throws JSONException {
        if (json == null || !(json.get(name) instanceof String value)) {
            throw new JSONException("Invalid follow-up response");
        }
        return value;
    }
}
