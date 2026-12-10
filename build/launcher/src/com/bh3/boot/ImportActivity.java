package com.bh3.boot;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * 启动页 + 内置服务端（CPython + mock30.py）+ 资源导入
 *
 * 流程：解压 assets/py/&lt;abi&gt; 与 assets/server → 起 python → 轮询 8899 → 导入页 → 开始游戏
 * 与游戏同包同 uid，写 files/StreamingAsb 不需要任何存储权限。
 */
public class ImportActivity extends Activity {

    private static final int REQ_ZIP = 0x1001;
    private static final String GAME_ACTIVITY =
            "com.miHoYo.overridenativeactivity.OverrideNativeActivity";
    private static final String GAME_PKG = "com.bh3.local";
    private static final int EXPECT_BUNDLES = 1288;
    private static final int HTTP_PORT = 8899;
    private static final String PREFS = "bh3boot";
    private static final String KEY_READY = "res_ready";
    private static final String KEY_BOOT = "py_boot";

    private WebView web;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private volatile boolean importing = false;
    private volatile boolean serverReady = false;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN,
                WindowManager.LayoutParams.FLAG_FULLSCREEN);

        FrameLayout root = new FrameLayout(this);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(true);
        s.setDomStorageEnabled(true);
        web.setWebViewClient(new WebViewClient());
        web.addJavascriptInterface(new Bridge(), "BH3");
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        web.loadUrl("file:///android_asset/boot/index.html");

        new Thread(new Runnable() {
            public void run() { bootstrap(); }
        }).start();
    }

    /* ---------------- 内置服务端 ---------------- */

    private String abiDir() {
        String a = (Build.SUPPORTED_ABIS != null && Build.SUPPORTED_ABIS.length > 0)
                ? Build.SUPPORTED_ABIS[0] : "x86_64";
        return a.startsWith("arm64") ? "aarch64" : "x86_64";
    }

    private void bootstrap() {
        File py = new File(getFilesDir(), "py");
        File srv = new File(getFilesDir(), "srv");
        String stamp = abiDir() + "|v1";
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);

        boolean need = !stamp.equals(sp.getString(KEY_BOOT, ""))
                || !new File(py, "bin/python3.14").exists();
        if (need) {
            js("BH3UI.progress(0,'解压内置运行时…')");
            try {
                if (py.exists()) deleteTree(py);
                if (srv.exists()) deleteTree(srv);
                unzipAsset("py_" + abiDir() + ".zip", py);
                unzipAsset("server.zip", srv);
                chmod(new File(py, "bin/python3.14"), "755");
                File[] sos = new File(py, "lib").listFiles();
                if (sos != null) for (File f : sos) if (f.isFile()) chmod(f, "755");
                sp.edit().putString(KEY_BOOT, stamp).apply();
            } catch (Exception e) {
                writeErr("unzip: " + e);
                js("BH3UI.done(false,'解压运行时失败: " + esc(String.valueOf(e.getMessage())) + "')");
                return;
            }
        }

        startPython(py, srv);

        for (int i = 0; i < 120; i++) {
            if (portOpen(HTTP_PORT)) {
                serverReady = true;
                js("BH3UI.progress(100,'服务端就绪 127.0.0.1:" + HTTP_PORT + "')");
                js("BH3UI.refresh()");
                return;
            }
            try { Thread.sleep(500); } catch (InterruptedException ignored) { }
        }
        js("BH3UI.done(false,'服务端未起来（8899 未监听），看 files/srv/run.log')");
    }

    private void startPython(File py, File srv) {
        try {
            ProcessBuilder pb = new ProcessBuilder(
                    new File(py, "bin/python3.14").getAbsolutePath(), "-u", "mock30.py");
            pb.directory(srv);
            pb.redirectErrorStream(true);
            pb.redirectOutput(new File(srv, "run.log"));
            Map<String, String> env = pb.environment();
            env.put("LD_LIBRARY_PATH", new File(py, "lib").getAbsolutePath());
            env.put("PYTHONHOME", py.getAbsolutePath());
            env.put("BH3_HTTP_PORT", String.valueOf(HTTP_PORT));
            env.put("BH3_NO_PROXY", "1");
            env.put("BH3_NO_TLS", "1");
            env.put("BH3_LOG", new File(srv, "mock30.log").getAbsolutePath());
            env.put("BH3_STREAM_ASB",
                    new File(getExternalFilesDir(null), "StreamingAsb/android").getAbsolutePath());
            pb.start();
        } catch (Exception e) {
            js("BH3UI.done(false,'启动服务端失败: " + esc(String.valueOf(e.getMessage())) + "')");
        }
    }

    private boolean portOpen(int port) {
        Socket s = new Socket();
        try {
            s.connect(new InetSocketAddress("127.0.0.1", port), 400);
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { s.close(); } catch (IOException ignored) { }
        }
    }

    private void unzipAsset(String assetZip, File dest) throws IOException {
        if (!dest.exists() && !dest.mkdirs()) throw new IOException("mkdirs " + dest);
        InputStream in = getAssets().open(assetZip);
        ZipInputStream zis = new ZipInputStream(in);
        byte[] buf = new byte[1 << 16];
        ZipEntry e;
        int n = 0;
        while ((e = zis.getNextEntry()) != null) {
            String name = e.getName();
            if (name.endsWith("/")) { new File(dest, name).mkdirs(); continue; }
            File out = new File(dest, name);
            File parent = out.getParentFile();
            if (parent != null && !parent.exists()) parent.mkdirs();
            OutputStream os = new FileOutputStream(out);
            int r;
            while ((r = zis.read(buf)) > 0) os.write(buf, 0, r);
            os.close();
            n++;
        }
        zis.close();
        if (n == 0) throw new IOException("empty zip: " + assetZip);
    }

    private void writeErr(String msg) {
        try {
            FileOutputStream os = new FileOutputStream(new File(getFilesDir(), "boot_err.txt"), true);
            os.write((System.currentTimeMillis() + " " + msg + "\n").getBytes());
            os.close();
        } catch (Exception ignored) { }
    }

    private void chmod(File f, String mode) {
        try {
            Runtime.getRuntime().exec(new String[]{"chmod", mode, f.getAbsolutePath()}).waitFor();
        } catch (Exception ignored) { }
    }

    private void deleteTree(File f) {
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) deleteTree(k);
        f.delete();
    }

    /* ---------------- 资源导入 ---------------- */

    private File resDir() {
        return new File(getExternalFilesDir(null), "StreamingAsb");
    }

    private int countBundles(File dir) {
        if (dir == null || !dir.isDirectory()) return 0;
        int[] n = {0};
        walk(dir, n);
        return n[0];
    }

    private void walk(File f, int[] n) {
        File[] kids = f.listFiles();
        if (kids == null) return;
        for (File k : kids) {
            if (k.isDirectory()) walk(k, n);
            else if (k.getName().endsWith(".unity3d")) n[0]++;
        }
    }

    private void js(String code) {
        ui.post(new Runnable() {
            public void run() {
                if (web != null) web.evaluateJavascript(code, null);
            }
        });
    }

    private static String esc(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ") + "\"";
    }

    /* ---------------- JS 桥 ---------------- */

    private class Bridge {
        @JavascriptInterface
        public boolean isReady() { return countBundles(resDir()) >= EXPECT_BUNDLES; }

        @JavascriptInterface
        public int readyCount() { return countBundles(resDir()); }

        @JavascriptInterface
        public int expect() { return EXPECT_BUNDLES; }

        @JavascriptInterface
        public boolean serverUp() { return serverReady; }

        @JavascriptInterface
        public void pickZip() {
            if (importing) return;
            Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            i.addCategory(Intent.CATEGORY_OPENABLE);
            i.setType("application/zip");
            i.putExtra(Intent.EXTRA_MIME_TYPES,
                    new String[]{"application/zip", "application/x-zip-compressed", "application/octet-stream"});
            try {
                startActivityForResult(i, REQ_ZIP);
            } catch (Exception e) {
                i.setType("*/*");
                startActivityForResult(i, REQ_ZIP);
            }
        }

        @JavascriptInterface
        public void startGame() {
            if (importing) return;
            if (!isReady()) { js("BH3UI.toast('资源未就绪，请先导入资源包')"); return; }
            if (!serverReady) { js("BH3UI.toast('内置服务端未就绪，请稍候')"); return; }
            js("BH3UI.gmNow()");
            Intent i = new Intent();
            i.setClassName(GAME_PKG, GAME_ACTIVITY);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            try {
                startActivity(i);
            } catch (Exception e) {
                js("BH3UI.toast('拉起游戏失败：" + esc(String.valueOf(e.getMessage())) + "')");
            }
        }

        @JavascriptInterface
        public void openGm() { js("BH3UI.gm('http://127.0.0.1:" + HTTP_PORT + "/gm')"); }

        @JavascriptInterface
        public void openUrl(final String url) {
            ui.post(new Runnable() {
                public void run() {
                    Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    try { startActivity(i); } catch (Exception ignored) { }
                }
            });
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req != REQ_ZIP || res != RESULT_OK || data == null) return;
        final Uri uri = data.getData();
        if (uri == null) return;
        importing = true;
        js("BH3UI.progress(0,'开始解压…')");
        new Thread(new Runnable() {
            public void run() { doImport(uri); }
        }).start();
    }

    private void doImport(Uri uri) {
        File dest = resDir();
        if (!dest.exists() && !dest.mkdirs()) { finishImport(false, "无法创建目录：" + dest); return; }
        long bytes = 0;
        int entries = 0;
        try {
            InputStream in = getContentResolver().openInputStream(uri);
            ZipInputStream zis = new ZipInputStream(in);
            byte[] buf = new byte[1 << 18];
            ZipEntry e;
            File lastDir = null;
            while ((e = zis.getNextEntry()) != null) {
                String name = e.getName();
                if (name.startsWith("StreamingAsb/")) name = name.substring("StreamingAsb/".length());
                if (name.length() == 0 || name.startsWith("__MACOSX")) continue;
                File out = new File(dest, name);
                if (e.isDirectory()) { out.mkdirs(); continue; }
                File parent = out.getParentFile();
                if (parent != null && !parent.equals(lastDir) && !parent.exists()) parent.mkdirs();
                lastDir = parent;
                OutputStream os = new FileOutputStream(out);
                int n;
                while ((n = zis.read(buf)) > 0) { os.write(buf, 0, n); bytes += n; }
                os.close();
                entries++;
                if (entries % 10 == 0) {
                    int pct = Math.min(99, entries * 100 / EXPECT_BUNDLES);
                    js("BH3UI.progress(" + pct + ",'已解压 " + entries + " 个文件 / " + (bytes >> 20) + " MB')");
                }
            }
            zis.close();
        } catch (Exception ex) {
            finishImport(false, "解压失败：" + ex);
            return;
        }
        int cnt = countBundles(dest);
        if (cnt < EXPECT_BUNDLES) { finishImport(false, "资源不完整：" + cnt + " / " + EXPECT_BUNDLES); return; }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean(KEY_READY, true).apply();
        finishImport(true, "导入完成：" + cnt + " 个资源包");
    }

    private void finishImport(boolean ok, String msg) {
        importing = false;
        js("BH3UI.done(" + ok + "," + esc(msg) + ")");
    }
}
