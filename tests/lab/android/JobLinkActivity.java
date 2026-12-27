package dev.al.lab;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.widget.LinearLayout;
import android.widget.ScrollView;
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
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(Color.rgb(247, 249, 253));
        scroll.addView(content);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            var bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            int margin = Math.round(24 * getResources().getDisplayMetrics().density);
            view.setPadding(bars.left + margin, bars.top + margin, bars.right + margin, bars.bottom + margin);
            return WindowInsets.CONSUMED;
        });
        setContentView(scroll);
        var bars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        getWindow().getInsetsController().setSystemBarsAppearance(bars, bars);
    }

    @Override
    protected void onResume() {
        super.onResume();
        int request = ++generation;
        display("Verifying access…");
        SharedPreferences local = getSharedPreferences(LabApi.deploymentStore("lab"), MODE_PRIVATE);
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
        Runnable result;
        try {
            LabApi.Job job = client.status(binding);
            result = () -> displayJob(binding, job);
        } catch (LabApi.AccessDenied ex) {
            result = () -> display("Access denied");
        } catch (JSONException | IOException ex) {
            result = () -> display("Job unavailable");
        }
        Runnable verified = result;
        runOnUiThread(() -> {
            if (request == generation && !isDestroyed() && !isFinishing()) {
                verified.run();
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

    private void display(String heading) {
        content.removeAllViews();
        TextView title = line(heading, 28);
        title.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        title.setAccessibilityHeading(true);
    }

    private void displayJob(LabApi.Binding binding, LabApi.Job job) {
        display("Job details");
        TextView status = line(job.label(), 24);
        status.setTextColor("failed".equals(job.status()) ? Color.rgb(150, 43, 32) : Color.rgb(32, 75, 96));
        status.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        if (job.exitCode() != null) {
            line("Exit code " + job.exitCode(), 17);
        }
        field("Project", binding.project(), false);
        field("Machine", binding.machine(), false);
        field("Git revision", binding.sha(), true);
        field("Operation ID", binding.operationId(), true);
    }

    private void field(String label, String value, boolean identifier) {
        TextView caption = line(label, 14);
        caption.setPadding(0, Math.round(16 * getResources().getDisplayMetrics().density), 0, 0);
        caption.setTextColor(Color.rgb(64, 81, 102));
        caption.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        TextView text = line(value, identifier ? 14 : 18);
        if (identifier) {
            text.setTypeface(Typeface.MONOSPACE);
        }
        text.setTextIsSelectable(true);
    }

    private TextView line(String value, int size) {
        TextView text = new TextView(this);
        text.setTextSize(size);
        text.setTextColor(Color.rgb(20, 33, 54));
        text.setText(value);
        content.addView(text);
        return text;
    }
}
