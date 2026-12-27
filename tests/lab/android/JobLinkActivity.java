package dev.al.lab;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.view.WindowInsets;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import org.json.JSONException;
import org.json.JSONObject;

/** An external notification may read only the already saved and currently authorized attempt. */
public final class JobLinkActivity extends Activity {
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LinearLayout content;
    private LabApi api;
    private int generation;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setBackgroundColor(Color.rgb(247, 249, 253));
        content.setOnApplyWindowInsetsListener((view, insets) -> {
            var bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            int margin = Math.round(24 * getResources().getDisplayMetrics().density);
            view.setPadding(bars.left + margin, bars.top + margin, bars.right + margin, bars.bottom + margin);
            return WindowInsets.CONSUMED;
        });
        setContentView(content);
    }

    @Override
    protected void onResume() {
        super.onResume();
        int request = ++generation;
        display("Verifying access…");
        SharedPreferences local = getSharedPreferences("lab", MODE_PRIVATE);
        String ticket = local.getString("ticket", null);
        String saved = local.getString("binding", null);
        if (local.getBoolean("denied", false) || ticket == null || saved == null) {
            display("Access denied");
            return;
        }
        try {
            LabApi.Binding binding = LabApi.Binding.fromJson(new JSONObject(saved));
            if (!Intent.ACTION_VIEW.equals(getIntent().getAction())
                    || !("al-lab://jobs/" + binding.operationId()).equals(getIntent().getDataString())) {
                display("Job unavailable");
                return;
            }
            LabApi client = new LabApi(ticket);
            api = client;
            worker.execute(() -> readResult(client, binding, request));
        } catch (JSONException ex) {
            display("Job unavailable");
        }
    }

    private void readResult(LabApi client, LabApi.Binding binding, int request) {
        String[] result;
        try {
            LabApi.Job job = client.status(binding);
            result = new String[]{"Job details", binding.project(), binding.machine(), binding.sha(),
                    binding.operationId(), job.status(), job.exitCode() == null ? "" : "Exit code " + job.exitCode()};
        } catch (LabApi.AccessDenied ex) {
            result = new String[]{"Access denied"};
        } catch (JSONException | IOException ex) {
            result = new String[]{"Job unavailable"};
        }
        String[] verified = result;
        runOnUiThread(() -> {
            if (request == generation && !isDestroyed() && !isFinishing()) {
                display(verified);
            }
        });
    }

    @Override
    protected void onPause() {
        ++generation;
        if (api != null) {
            api.close();
            api = null;
        }
        display("Verifying access…");
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    private void display(String... lines) {
        content.removeAllViews();
        for (String line : lines) {
            if (!line.isEmpty()) {
                TextView text = new TextView(this);
                text.setTextSize(content.getChildCount() == 0 ? 26 : 17);
                text.setTextColor(Color.rgb(20, 33, 54));
                text.setText(line);
                content.addView(text);
            }
        }
    }
}
