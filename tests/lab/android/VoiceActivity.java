package dev.al.lab;

import android.app.Activity;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Insets;
import android.os.Bundle;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.util.Base64;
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
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.json.JSONException;
import org.json.JSONObject;

public final class VoiceActivity extends Activity {
    private static final int BODY_LIMIT = 9999;
    private static final int INK = Color.rgb(20, 37, 50);
    private static final int PAPER = Color.rgb(244, 246, 247);
    private static final String ENTER_COMMAND = "Wpisz polecenie";
    private static final String DENIED = "Brak dostępu";
    private static final String UNCERTAIN = "Nie można potwierdzić stanu operacji";
    private static final String STORE_FAILED = "Nie można zapisać operacji";
    private static final String REVOKED = "revoked";
    private static final Object WRITE_LOCK = new Object();
    private static final Set<String> deniedScopes = new HashSet<>();

    private enum Request {
        PREVIEW("preview", "text"),
        CONFIRM("confirm", "preview"),
        CANCEL("cancel", "preview");

        final String path;
        final String key;

        Request(String path, String key) {
            this.path = path;
            this.key = key;
        }
    }

    private record Preview(String id, String project, String machine, String repo, String sha) {
        static Preview parse(JSONObject body) throws JSONException {
            JSONObject action = body.getJSONObject("action");
            String id = field(body, "preview");
            String sha = field(action, "sha");
            if (!id.matches("[0-9a-f]{32}") || !sha.matches("[0-9a-f]{40}")) {
                throw new JSONException("Invalid voice preview");
            }
            return new Preview(id, field(action, "project"), field(action, "machine"), field(action, "repo"), sha);
        }

        String describe() {
            return "Projekt: " + project + "\nMaszyna: " + machine + "\nRepozytorium: " + repo + "\nSHA: " + sha;
        }
    }

    private record Pending(Request request, Preview preview) {
        static Pending parse(String stored) throws JSONException {
            JSONObject body = new JSONObject(stored);
            Request request = Request.valueOf(field(body, "request"));
            if (request == Request.PREVIEW) {
                throw new JSONException("Invalid pending action");
            }
            return new Pending(request, Preview.parse(body));
        }

        String encode() throws JSONException {
            JSONObject binding = new JSONObject()
                    .put("project", preview.project()).put("machine", preview.machine())
                    .put("repo", preview.repo()).put("sha", preview.sha());
            return new JSONObject().put("request", request.name())
                    .put("preview", preview.id()).put("action", binding).toString();
        }
    }

    private record Outcome(String label, boolean blocked, Preview preview, Request retry, String operationId) {
        static Outcome label(String label) {
            return new Outcome(label, false, null, null, null);
        }

        static Outcome blocked(String label) {
            return new Outcome(label, true, null, null, null);
        }
    }

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LabApi api;
    private SharedPreferences writes;
    private String writeScope;
    private EditText transcript;
    private TextView status;
    private TextView details;
    private Button showPreview;
    private Button confirm;
    private Button cancel;
    private Preview preview;
    private Request pendingWrite;
    private boolean busy;
    private boolean blocked;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        createContent();
        String ticket = getIntent().getStringExtra("ticket");
        String requestedEndpoint = getIntent().getStringExtra("endpoint");
        String endpoint = requestedEndpoint == null ? LabApi.DEFAULT_ENDPOINT : requestedEndpoint;
        try {
            if (ticket == null || !ticket.matches("[0-9a-f]{32}")) {
                show(Outcome.blocked(DENIED));
                return;
            }
            api = new LabApi(ticket, endpoint);
            writes = getSharedPreferences("voice-lab-writes", MODE_PRIVATE);
            writeScope = scopeKey(endpoint, ticket);
        } catch (IllegalArgumentException ex) {
            show(Outcome.blocked(DENIED));
            return;
        }

        try {
            synchronized (WRITE_LOCK) {
                if (isDenied()) {
                    show(Outcome.blocked(DENIED));
                    return;
                }
                Pending pending = readPending();
                if (pending != null) {
                    show(retry(pending.preview(), pending.request()));
                    return;
                }
            }
            boolean sameScope = saved != null && writeScope.equals(saved.getString("writeScope"));
            String text = sameScope ? saved.getString("transcript") : getIntent().getStringExtra("transcript");
            transcript.setText(text == null ? "" : text);
            show(sameScope && saved.getBoolean("blocked")
                    ? Outcome.blocked(saved.getString("status")) : Outcome.label(ENTER_COMMAND));
        } catch (IllegalArgumentException | JSONException ex) {
            show(Outcome.blocked(STORE_FAILED));
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle saved) {
        super.onSaveInstanceState(saved);
        if (writeScope != null && pendingWrite == null) {
            saved.putString("writeScope", writeScope);
            if (!blocked) {
                saved.putString("transcript", transcript.getText().toString());
            }
            saved.putBoolean("blocked", blocked);
            saved.putString("status", status.getText().toString());
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (writeScope != null && scopeDenied()) {
            show(Outcome.blocked(DENIED));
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

    private void send(Request request) {
        if (busy || blocked || (pendingWrite != null && pendingWrite != request)) {
            return;
        }
        Preview selected = preview;
        boolean preparing = request == Request.PREVIEW;
        if (!preparing && selected == null) {
            return;
        }
        Pending pending = preparing ? null : new Pending(request, selected);
        JSONObject body;
        try {
            String value = preparing ? transcript.getText().toString() : selected.id();
            body = new JSONObject().put(request.key, value);
            if (preparing && (value.isBlank() || body.toString().getBytes(StandardCharsets.UTF_8).length > BODY_LIMIT)) {
                show(Outcome.label("Nieprawidłowe polecenie"));
                return;
            }
        } catch (JSONException ex) {
            show(Outcome.label("Nieprawidłowe polecenie"));
            return;
        }
        if (preparing) {
            preview = null;
            details.setText("");
            getSystemService(InputMethodManager.class).hideSoftInputFromWindow(transcript.getWindowToken(), 0);
        } else {
            if (!saveBeforeWrite(pending)) {
                return;
            }
            pendingWrite = request;
        }
        busy = true;
        status.setText("Oczekiwanie na odpowiedź");
        updateButtons();
        worker.execute(() -> {
            Outcome result = perform(request, body, selected, pending);
            runOnUiThread(() -> {
                if (!isDestroyed() && !isFinishing()) {
                    show(scopeDenied() ? Outcome.blocked(DENIED) : result);
                }
            });
        });
    }

    private Outcome perform(Request request, JSONObject submission, Preview selected, Pending pending) {
        try {
            if (scopeDenied()) {
                return Outcome.blocked(DENIED);
            }
            LabApi.VoiceResponse response = api.postVoice(request.path, submission);
            Outcome result = outcome(request, selected, response);
            if (pending != null && resolved(response) && !clearPending(pending)) {
                return retry(selected, request);
            }
            return result;
        } catch (LabApi.AccessDenied ex) {
            revoke();
            return Outcome.blocked(DENIED);
        } catch (IOException | JSONException ex) {
            return request == Request.PREVIEW ? Outcome.label("Podgląd niedostępny") : retry(selected, request);
        }
    }

    private static boolean resolved(LabApi.VoiceResponse response) throws JSONException {
        if (response.code() == 200) {
            return true;
        }
        return response.code() == 409 && !field(response.body(), "status").equals("uncertain");
    }

    private boolean saveBeforeWrite(Pending selected) {
        synchronized (WRITE_LOCK) {
            if (isDenied()) {
                show(Outcome.blocked(DENIED));
                return false;
            }
            try {
                Pending existing = readPending();
                if (existing != null && !existing.equals(selected)) {
                    transcript.setText("");
                    show(retry(existing.preview(), existing.request()));
                    return false;
                }
                if (writes.edit().putString(writeScope, selected.encode()).commit()) {
                    return true;
                }
            } catch (IllegalArgumentException | JSONException ex) {
                // A stored action that cannot be verified must not be overwritten.
            }
            show(Outcome.blocked(STORE_FAILED));
            return false;
        }
    }

    private boolean clearPending(Pending completed) throws JSONException {
        synchronized (WRITE_LOCK) {
            return isDenied() || !completed.equals(readPending()) || writes.edit().remove(writeScope).commit();
        }
    }

    private Pending readPending() throws JSONException {
        String value = writes.getString(writeScope, null);
        return value == null ? null : Pending.parse(value);
    }

    private boolean isDenied() {
        return deniedScopes.contains(writeScope) || REVOKED.equals(writes.getString(writeScope, null));
    }

    private boolean scopeDenied() {
        synchronized (WRITE_LOCK) {
            return isDenied();
        }
    }

    private void revoke() {
        synchronized (WRITE_LOCK) {
            deniedScopes.add(writeScope);
            if (!writes.edit().putString(writeScope, REVOKED).commit()) {
                writes.edit().remove(writeScope).commit();
            }
        }
    }

    private static String scopeKey(String endpoint, String ticket) {
        try {
            byte[] input = (endpoint + "\n" + ticket).getBytes(StandardCharsets.UTF_8);
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(input);
            return Base64.encodeToString(digest, Base64.NO_WRAP | Base64.URL_SAFE);
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException("SHA-256 unavailable", ex);
        }
    }

    private static Outcome outcome(Request request, Preview selected, LabApi.VoiceResponse response)
            throws JSONException {
        JSONObject body = response.body();
        String marker = field(body, "status");
        if (request == Request.PREVIEW) {
            if (response.code() == 200 && marker.equals("ready")) {
                return new Outcome("Podgląd gotowy", false, Preview.parse(body), null, null);
            }
            if (response.code() == 422) {
                return Outcome.label(switch (marker) {
                    case "ambiguous" -> "Brak jednoznacznego celu";
                    case "unknown" -> "Polecenie nierozpoznane";
                    case "invalid" -> "Nieprawidłowe polecenie";
                    default -> throw new JSONException("Unexpected voice preview status");
                });
            }
        } else if (response.code() == 200) {
            if (request == Request.CANCEL && marker.equals("cancelled")) {
                return Outcome.label("Podgląd anulowany");
            }
            if (request == Request.CONFIRM && marker.equals("accepted")) {
                String operationId = field(body, "operationId");
                if (!operationId.equals(selected.id()) || !selected.sha().equals(field(body, "sha"))
                        || !selected.machine().equals(field(body, "machine"))) {
                    throw new JSONException("Invalid voice confirmation");
                }
                return new Outcome("Operacja przyjęta", false, selected, null, operationId);
            }
        } else if (response.code() == 409) {
            return switch (marker) {
                case "cancelled" -> Outcome.label("Podgląd anulowany");
                case "stale" -> Outcome.label("Podgląd nieaktualny");
                case "accepted" -> Outcome.blocked("Operacja została już przyjęta");
                case "uncertain" -> Outcome.blocked(UNCERTAIN);
                default -> throw new JSONException("Unexpected voice write status");
            };
        } else if (response.code() == 404 && marker.equals("unknown_preview")) {
            return Outcome.blocked("Nie znaleziono podglądu");
        }
        throw new JSONException("Unexpected voice response");
    }

    private static String field(JSONObject body, String name) throws JSONException {
        Object value = body.get(name);
        if (!(value instanceof String text) || text.isBlank() || text.chars().anyMatch(Character::isISOControl)) {
            throw new JSONException("Invalid voice response field");
        }
        return text;
    }

    private static Outcome retry(Preview preview, Request request) {
        String label = request == Request.CONFIRM
                ? "Brak potwierdzenia. Ponów zatwierdzenie."
                : "Brak potwierdzenia. Ponów anulowanie.";
        return new Outcome(label, false, preview, request, null);
    }

    private void show(Outcome outcome) {
        busy = false;
        blocked = outcome.blocked();
        pendingWrite = outcome.retry();
        preview = outcome.operationId() == null ? outcome.preview() : null;
        if (outcome.label().equals(DENIED)) {
            getIntent().removeExtra("transcript");
            transcript.setText("");
        }
        status.setText(outcome.label());
        details.setText(outcome.preview() == null ? "" : outcome.preview().describe());
        if (outcome.operationId() != null) {
            details.append("\nOperacja: " + outcome.operationId());
        }
        updateButtons();
    }

    private void updateButtons() {
        boolean interactive = !busy && !blocked;
        boolean editable = interactive && pendingWrite == null;
        transcript.setEnabled(editable);
        showPreview.setEnabled(editable);
        confirm.setEnabled(interactive && preview != null && pendingWrite != Request.CANCEL);
        cancel.setEnabled(interactive && preview != null && pendingWrite != Request.CONFIRM);
    }

    private void createContent() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(PAPER);
        scroll.setOnApplyWindowInsetsListener((view, window) -> {
            Insets insets = window.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()
                    | WindowInsets.Type.ime());
            view.setPadding(insets.left, insets.top, insets.right, insets.bottom);
            return WindowInsets.CONSUMED;
        });
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(24), dp(20), dp(24), dp(24));
        scroll.addView(content);

        TextView heading = text(26);
        heading.setText("Podgląd polecenia głosowego");
        heading.setAccessibilityHeading(true);
        content.addView(heading);
        transcript = new EditText(this);
        transcript.setTextColor(INK);
        transcript.setHintTextColor(INK);
        transcript.setHint("Treść polecenia");
        transcript.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        transcript.setSingleLine(false);
        transcript.setHorizontallyScrolling(false);
        transcript.setMinLines(2);
        transcript.setGravity(Gravity.TOP | Gravity.START);
        transcript.setSaveEnabled(false);
        content.addView(transcript);
        showPreview = button(content, "Podgląd", Request.PREVIEW);
        status = text(18);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        content.addView(status);
        details = text(16);
        details.setTextIsSelectable(true);
        content.addView(details);
        confirm = button(content, "Zatwierdź", Request.CONFIRM);
        cancel = button(content, "Anuluj", Request.CANCEL);
        transcript.addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence value, int start, int count, int after) {}

            @Override
            public void onTextChanged(CharSequence value, int start, int before, int count) {
                if (!busy && !blocked && pendingWrite == null) {
                    show(Outcome.label(ENTER_COMMAND));
                }
            }

            @Override
            public void afterTextChanged(Editable value) {}
        });
        setContentView(scroll);
        getWindow().getInsetsController().setSystemBarsAppearance(
                WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS,
                WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS);
    }

    private Button button(LinearLayout content, String label, Request request) {
        Button button = new Button(this);
        button.setText(label);
        button.setAllCaps(false);
        button.setMinHeight(dp(48));
        button.setOnClickListener(view -> send(request));
        content.addView(button);
        return button;
    }

    private TextView text(int size) {
        TextView view = new TextView(this);
        view.setTextColor(INK);
        view.setTextSize(size);
        return view;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
