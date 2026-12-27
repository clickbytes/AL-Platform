package dev.al.lab;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;

import org.json.JSONException;
import org.json.JSONObject;

final class LabApi {
    private static final String BASE_URL = "http://127.0.0.1:38765";
    private static final int TIMEOUT_MS = 5000;
    private static final int RESPONSE_LIMIT = 8192;
    private final String ticket;

    record Binding(String operationId, String project, String machine, String sha) {
        static Binding fromJson(JSONObject json) throws JSONException {
            Binding binding = new Binding(
                    json.getString("operationId"),
                    json.getString("project"),
                    json.getString("machine"),
                    json.getString("sha"));
            if (!binding.operationId.matches("[0-9a-f]{32}")
                    || !binding.project.equals("demo")
                    || !binding.machine.equals("ubuntu-lab")
                    || !binding.sha.matches("[0-9a-f]{40}")) {
                throw new JSONException("Invalid binding");
            }
            return binding;
        }

        JSONObject toJson() throws JSONException {
            return new JSONObject()
                    .put("operationId", operationId)
                    .put("project", project)
                    .put("machine", machine)
                    .put("sha", sha);
        }
    }

    record Job(String status, Integer exitCode) {}

    LabApi(String ticket) {
        this.ticket = ticket;
    }

    Binding target() throws IOException, JSONException {
        return Binding.fromJson(request("/target", null));
    }

    void submit(Binding binding) throws IOException, JSONException {
        request("/jobs", binding.toJson());
    }

    Job status(Binding binding) throws IOException, JSONException {
        JSONObject json = request("/jobs/" + binding.operationId, null);
        if (!binding.equals(Binding.fromJson(json))) {
            throw new JSONException("Status binding mismatch");
        }
        String status = json.getString("status");
        Object rawExitCode = json.get("exitCode");
        boolean consistent = switch (status) {
            case "reserved", "running" -> rawExitCode == JSONObject.NULL;
            case "failed" -> rawExitCode instanceof Integer code && code != 0;
            case "passed" -> rawExitCode instanceof Integer code && code == 0;
            default -> false;
        };
        if (!consistent) {
            throw new JSONException("Invalid job status");
        }
        return new Job(status, rawExitCode == JSONObject.NULL ? null : (Integer) rawExitCode);
    }

    private JSONObject request(String path, JSONObject submission) throws IOException, JSONException {
        HttpURLConnection connection = (HttpURLConnection) new URL(BASE_URL + path)
                .openConnection(Proxy.NO_PROXY);
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(TIMEOUT_MS);
            connection.setReadTimeout(TIMEOUT_MS);
            connection.setRequestProperty("X-Lab-Ticket", ticket);
            connection.setRequestProperty("Accept", "application/json");
            if (submission != null) {
                byte[] body = submission.toString().getBytes(StandardCharsets.UTF_8);
                connection.setRequestMethod("POST");
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json");
                connection.setFixedLengthStreamingMode(body.length);
                try (OutputStream output = connection.getOutputStream()) {
                    output.write(body);
                }
            }

            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) {
                throw new IOException("Lab request unsuccessful");
            }
            if (submission != null) {
                return null;
            }
            try (InputStream input = connection.getInputStream()) {
                ByteArrayOutputStream body = new ByteArrayOutputStream();
                byte[] chunk = new byte[1024];
                int count;
                while ((count = input.read(chunk)) != -1) {
                    if (body.size() + count > RESPONSE_LIMIT) {
                        throw new IOException("Lab response too large");
                    }
                    body.write(chunk, 0, count);
                }
                return new JSONObject(body.toString(StandardCharsets.UTF_8.name()));
            }
        } finally {
            connection.disconnect();
        }
    }
}
