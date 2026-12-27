package dev.al.lab;

/** Checks which origins may receive the lab grant, without sending network traffic. */
public final class DeploymentOriginTest {
    public static void main(String[] args) {
        new LabApi("synthetic", LabApi.DEFAULT_ENDPOINT);
        String otherLoopback = "http://127.0.0.1:12345";
        if (LabApi.DEFAULT_ENDPOINT.startsWith("https://")) {
            reject(otherLoopback);
        } else {
            new LabApi("synthetic", otherLoopback);
        }
        reject("https://unrelated.invalid/path");
        reject("http://192.0.2.1:12345");
        reject("http://127.0.0.1:65536");
        reject("http://127.0.0.1:0");
    }

    private static void reject(String endpoint) {
        try {
            new LabApi("synthetic", endpoint);
        } catch (IllegalArgumentException expected) {
            return;
        }
        throw new AssertionError("Unexpected destination allowed: " + endpoint);
    }
}
