using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using HarmonyLib;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace Doorstop
{
    public class Entrypoint
    {
        public static void Start()
        {
            LokaUnityTranslator.Bootstrap.Start();
        }
    }
}

namespace LokaUnityTranslator
{
    internal static class Log
    {
        private static readonly object Sync = new object();
        public static string FilePath = Path.Combine(Bootstrap.Dir, "translator.log");

        public static void Write(string message)
        {
            try
            {
                lock (Sync)
                {
                    File.AppendAllText(
                        FilePath,
                        "[" + DateTime.Now.ToString("HH:mm:ss.fff") + "] " + message + "\n");
                }
            }
            catch { }
        }
    }

    internal static class Bootstrap
    {
        public static readonly string Dir =
            Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? ".";

        public static string ConfigPath { get { return Path.Combine(Dir, "config.json"); } }
        public static string MissingPath { get { return Path.Combine(Dir, "missing.log"); } }

        public static void Start()
        {
            try { File.WriteAllText(Log.FilePath, ""); } catch { }
            Log.Write("loka universal plugin bootstrap dir=" + Dir);
            var wait = new Thread(Worker) { IsBackground = true, Name = "LokaUnityBootstrap" };
            wait.Start();
        }

        private static bool IsUnityReady()
        {
            try
            {
                var appType = AccessTools.TypeByName("UnityEngine.Application");
                if (appType != null)
                {
                    var prop = AccessTools.Property(appType, "isPlaying");
                    if (prop != null)
                    {
                        var val = prop.GetValue(null, null);
                        if (val is bool) return true;
                    }
                }
            }
            catch { }

            try
            {
                using (var p = Process.GetCurrentProcess())
                {
                    if (p.MainWindowHandle != IntPtr.Zero) return true;
                }
            }
            catch { }
            return false;
        }

        private static void Worker()
        {
            try
            {
                bool ready = false;
                for (int i = 0; i < 1200 && !ready; i++)
                {
                    if (IsUnityReady())
                    {
                        ready = true;
                        Log.Write("unity ready after " + (i * 100) + "ms");
                        break;
                    }
                    Thread.Sleep(100);
                }

                if (!ready)
                {
                    Log.Write("unity never became ready, abort");
                    return;
                }

                Thread.Sleep(300);

                for (int attempt = 0; attempt < 120; attempt++)
                {
                    try
                    {
                        Translation.Init();
                        int patched = Patches.Install();
                        Log.Write("patches installed count=" + patched + " (attempt " + attempt + ")");
                        if (patched > 0)
                        {
                            Translation.StartOnlineWorker();
                            return;
                        }
                    }
                    catch (Exception e)
                    {
                        Log.Write("patch attempt " + attempt + " failed: " + e.GetType().Name + ": " + e.Message);
                    }
                    Thread.Sleep(500);
                }
                Log.Write("gave up installing patches");
            }
            catch (Exception e)
            {
                Log.Write("worker fatal: " + e);
            }
        }
    }

    internal static class Translation
    {
        internal static readonly object Sync = new object();
        private static readonly Dictionary<string, string> Map = new Dictionary<string, string>();
        private static readonly List<Template> Templates = new List<Template>();
        private static readonly HashSet<string> Queued = new HashSet<string>();
        private static readonly Queue<string> OnlineQueue = new Queue<string>();
        public static readonly HashSet<string> Missing = new HashSet<string>();
        private static bool _onlineStarted;
        private static DateTime _lastMapWriteUtc = DateTime.MinValue;
        private static long _nextReloadTick;

        public static string SourceLang = "ja";
        public static string Lang = "en";
        public static bool OnlineFallback = true;
        public static string BridgeUrl = "";
        private static string _mapPath;

        private sealed class Ratio
        {
            public int SourceLen;
            public int TargetLen;
        }

        private sealed class Template
        {
            public string Source;
            public string Target;
            public Regex Pattern;
        }

        private static readonly ConditionalWeakTable<object, Ratio> Ratios =
            new ConditionalWeakTable<object, Ratio>();

        private static readonly Regex Placeholder = new Regex(@"\{(\d+)(?::[^}]*)?\}", RegexOptions.Compiled);

        public static void RecordRatio(object instance, int sourceLen, int targetLen)
        {
            if (instance == null || sourceLen <= 0 || targetLen <= 0) return;
            try
            {
                Ratio existing;
                if (Ratios.TryGetValue(instance, out existing))
                {
                    existing.SourceLen = sourceLen;
                    existing.TargetLen = targetLen;
                }
                else
                {
                    Ratios.Add(instance, new Ratio { SourceLen = sourceLen, TargetLen = targetLen });
                }
            }
            catch { }
        }

        public static int ScaleVisible(object instance, int value)
        {
            if (instance == null || value <= 0) return value;
            Ratio r;
            if (!Ratios.TryGetValue(instance, out r) || r.SourceLen <= 0) return value;
            if (value >= int.MaxValue / 2) return r.TargetLen;
            long scaled = ((long)value * r.TargetLen + r.SourceLen / 2) / r.SourceLen;
            if (scaled > r.TargetLen) scaled = r.TargetLen;
            return (int)scaled;
        }

        public static void Init()
        {
            try
            {
                if (File.Exists(Bootstrap.ConfigPath))
                {
                    string cfg = File.ReadAllText(Bootstrap.ConfigPath, Encoding.UTF8);
                    var obj = JObject.Parse(cfg);
                    var sl = obj["sourceLanguage"];
                    if (sl != null && sl.Type == JTokenType.String) SourceLang = sl.ToString();
                    var tl = obj["targetLanguage"];
                    if (tl != null && tl.Type == JTokenType.String) Lang = tl.ToString();
                    var of = obj["onlineFallback"];
                    if (of != null && of.Type == JTokenType.Boolean) OnlineFallback = (bool)of;
                    var bu = obj["bridgeUrl"];
                    if (bu != null && bu.Type == JTokenType.String) BridgeUrl = bu.ToString().Trim();
                }
            }
            catch (Exception e) { Log.Write("config read failed: " + e.Message); }

            _mapPath = Path.Combine(Bootstrap.Dir, "translations_" + Lang + ".json");
            Log.Write("loading " + _mapPath + " sl=" + SourceLang + " tl=" + Lang +
                      " online=" + OnlineFallback + " bridge=" + (string.IsNullOrEmpty(BridgeUrl) ? "<none>" : BridgeUrl));
            LoadMap();
        }

        private static void LoadMap()
        {
            lock (Sync)
            {
                Map.Clear();
                Templates.Clear();
                if (!string.IsNullOrEmpty(_mapPath) && File.Exists(_mapPath))
                {
                    string json = File.ReadAllText(_mapPath, Encoding.UTF8);
                    var raw = JsonConvert.DeserializeObject<Dictionary<string, string>>(json);
                    if (raw != null)
                    {
                        foreach (var kv in raw)
                        {
                            if (string.IsNullOrEmpty(kv.Key)) continue;
                            Map[kv.Key] = kv.Value ?? "";
                            if (kv.Key.Contains("{")) AddTemplate(kv.Key, kv.Value ?? "");
                        }
                    }
                    _lastMapWriteUtc = File.GetLastWriteTimeUtc(_mapPath);
                }
            }
            Log.Write("loaded " + Map.Count + " strings, " + Templates.Count + " templates");
        }

        public static void MaybeHotReload()
        {
            long now = DateTime.UtcNow.Ticks;
            if (now < _nextReloadTick) return;
            _nextReloadTick = now + TimeSpan.TicksPerSecond * 2;
            try
            {
                if (string.IsNullOrEmpty(_mapPath) || !File.Exists(_mapPath)) return;
                DateTime mtime = File.GetLastWriteTimeUtc(_mapPath);
                if (mtime > _lastMapWriteUtc)
                {
                    Log.Write("hot-reloading updated dictionary");
                    LoadMap();
                }
            }
            catch (Exception e) { Log.Write("hot-reload check failed: " + e.Message); }
        }

        private static void AddTemplate(string source, string target)
        {
            try
            {
                var parts = Placeholder.Split(source);
                var sb = new StringBuilder("^");
                for (int i = 0; i < parts.Length; i++)
                {
                    if (i % 2 == 0) sb.Append(Regex.Escape(parts[i]));
                    else sb.Append("(.*?)");
                }
                sb.Append("$");
                Templates.Add(new Template
                {
                    Source = source,
                    Target = target,
                    Pattern = new Regex(sb.ToString(), RegexOptions.Compiled | RegexOptions.Singleline)
                });
            }
            catch { }
        }

        public static bool HasTranslatable(string s)
        {
            string sl = (SourceLang ?? "ja").ToLowerInvariant();
            if (sl.StartsWith("ja"))
            {
                for (int i = 0; i < s.Length; i++)
                {
                    char c = s[i];
                    if ((c >= 0x3040 && c <= 0x30FF) || (c >= 0x4E00 && c <= 0x9FFF) || (c >= 0xFF66 && c <= 0xFF9F))
                        return true;
                }
                return false;
            }
            if (sl.StartsWith("zh"))
            {
                for (int i = 0; i < s.Length; i++)
                {
                    char c = s[i];
                    if ((c >= 0x3400 && c <= 0x4DBF) || (c >= 0x4E00 && c <= 0x9FFF) || (c >= 0xF900 && c <= 0xFAFF))
                        return true;
                }
                return false;
            }
            if (sl.StartsWith("ko"))
            {
                for (int i = 0; i < s.Length; i++)
                {
                    char c = s[i];
                    if ((c >= 0xAC00 && c <= 0xD7AF) || (c >= 0x1100 && c <= 0x11FF) || (c >= 0x3130 && c <= 0x318F))
                        return true;
                }
                return false;
            }
            for (int i = 0; i < s.Length; i++)
            {
                if (char.IsLetter(s[i])) return true;
            }
            return false;
        }

        private static string Normalize(string s)
        {
            return s.Replace("\r\n", "\n").Replace('\u00A0', ' ');
        }

        public static string Translate(string source)
        {
            if (string.IsNullOrEmpty(source)) return null;
            try
            {
                if (!HasTranslatable(source)) return null;

                string key = Normalize(source);
                string direct = LookupSingle(key);
                if (direct != null) return direct;

                if (key.IndexOf('\n') >= 0)
                {
                    string[] parts = Regex.Split(key, "(\r?\n)");
                    var sb = new StringBuilder();
                    bool changed = false;
                    for (int i = 0; i < parts.Length; i++)
                    {
                        string part = parts[i];
                        if (part.Length == 0 || part == "\n" || part == "\r\n")
                        {
                            sb.Append(part);
                            continue;
                        }
                        string t = LookupSingle(part);
                        if (t != null)
                        {
                            sb.Append(t);
                            changed = true;
                        }
                        else
                        {
                            sb.Append(part);
                            RememberMissing(part);
                        }
                    }
                    if (changed) return sb.ToString();
                }

                RememberMissing(source);
            }
            catch (Exception e)
            {
                Log.Write("translate error: " + e.Message);
            }
            return null;
        }

        private static string LookupSingle(string key)
        {
            string direct;
            lock (Sync)
            {
                if (Map.TryGetValue(key, out direct)) return direct;

                string trimmed = key.TrimEnd();
                if (trimmed.Length > 1 && trimmed.Length != key.Length)
                {
                    if (Map.TryGetValue(trimmed, out direct)) return direct;
                }
                if (trimmed.Length > 1 && trimmed[trimmed.Length - 1] < 128 &&
                    char.IsLetter(trimmed[trimmed.Length - 1]))
                {
                    string cut = trimmed.Substring(0, trimmed.Length - 1);
                    if (Map.TryGetValue(cut, out direct)) return direct;
                }

                for (int i = 0; i < Templates.Count; i++)
                {
                    var tpl = Templates[i];
                    var m = tpl.Pattern.Match(key);
                    if (!m.Success) continue;
                    return Placeholder.Replace(tpl.Target, mm =>
                    {
                        int idx;
                        if (int.TryParse(mm.Groups[1].Value, out idx) && idx >= 1 && idx <= m.Groups.Count - 1)
                            return m.Groups[idx].Value;
                        return mm.Value;
                    });
                }
            }
            return null;
        }

        private static void RememberMissing(string source)
        {
            lock (Sync)
            {
                if (Missing.Add(source))
                {
                    try { File.AppendAllText(Bootstrap.MissingPath, source.Replace("\n", "\\n") + "\n"); } catch { }
                    Log.Write("missing: " + source.Replace("\n", "\\n"));
                }
                if ((OnlineFallback || !string.IsNullOrEmpty(BridgeUrl)) && HasTranslatable(source) && Queued.Add(source))
                {
                    OnlineQueue.Enqueue(source);
                }
            }
        }

        public static void StartOnlineWorker()
        {
            if (!OnlineFallback && string.IsNullOrEmpty(BridgeUrl)) return;
            lock (Sync)
            {
                if (_onlineStarted) return;
                _onlineStarted = true;
            }
            var t = new Thread(OnlineWorker) { IsBackground = true, Name = "LokaUnityOnline" };
            t.Start();
        }

        private static void OnlineWorker()
        {
            Log.Write("online/bridge worker started");
            while (true)
            {
                string src = null;
                lock (Sync)
                {
                    if (OnlineQueue.Count > 0) src = OnlineQueue.Dequeue();
                }
                if (src == null) { Thread.Sleep(150); continue; }
                try
                {
                    string dst = null;
                    if (!string.IsNullOrEmpty(BridgeUrl))
                    {
                        dst = TryBridgeTranslate(src);
                    }
                    if (string.IsNullOrEmpty(dst) && OnlineFallback)
                    {
                        dst = MachineTranslate(src);
                    }
                    if (!string.IsNullOrEmpty(dst))
                    {
                        lock (Sync) { Map[Normalize(src)] = dst; }
                        SaveMap();
                        Log.Write("resolved: " + src.Replace("\n", "\\n") + " => " + dst.Replace("\n", "\\n"));
                    }
                }
                catch (Exception e)
                {
                    Log.Write("online error: " + e.Message);
                }
                Thread.Sleep(120);
            }
        }

        private static string TryBridgeTranslate(string text)
        {
            try
            {
                string url = BridgeUrl.TrimEnd('/') + "/api/runtime/translate";
                var payload = new JObject
                {
                    ["text"] = text,
                    ["source_lang"] = SourceLang,
                    ["target_lang"] = Lang,
                    ["online_fallback"] = OnlineFallback
                };
                byte[] bodyBytes = Encoding.UTF8.GetBytes(payload.ToString(Formatting.None));
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "POST";
                req.ContentType = "application/json; charset=utf-8";
                req.Timeout = 6000;
                req.ReadWriteTimeout = 6000;
                req.ContentLength = bodyBytes.Length;
                using (var s = req.GetRequestStream())
                {
                    s.Write(bodyBytes, 0, bodyBytes.Length);
                }
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var stream = resp.GetResponseStream())
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                {
                    var parsed = JObject.Parse(reader.ReadToEnd());
                    var tr = parsed["translated"];
                    if (tr != null && tr.Type == JTokenType.String)
                    {
                        string val = tr.ToString();
                        if (!string.IsNullOrEmpty(val)) return val;
                    }
                }
            }
            catch (Exception e)
            {
                Log.Write("bridge err: " + e.Message);
            }
            return null;
        }

        private static string MachineTranslate(string text)
        {
            string url = "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=" +
                         Uri.EscapeDataString(SourceLang) + "&tl=" +
                         Uri.EscapeDataString(Lang) + "&q=" + Uri.EscapeDataString(text);
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Timeout = 15000;
            req.ReadWriteTimeout = 15000;
            req.UserAgent = "Mozilla/5.0";
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var stream = resp.GetResponseStream())
            using (var reader = new StreamReader(stream, Encoding.UTF8))
            {
                string body = reader.ReadToEnd();
                var arr = JsonConvert.DeserializeObject(body) as JArray;
                if (arr == null || arr.Count == 0) return null;
                if (arr[0].Type == JTokenType.Array)
                {
                    var first = arr[0] as JArray;
                    if (first != null && first.Count > 0) return first[0].ToString();
                }
                return arr[0].ToString();
            }
        }

        private static void SaveMap()
        {
            try
            {
                string json;
                lock (Sync)
                {
                    json = JsonConvert.SerializeObject(Map, Formatting.Indented);
                }
                string tmp = _mapPath + ".tmp";
                File.WriteAllText(tmp, json, new UTF8Encoding(false));
                if (File.Exists(_mapPath)) File.Delete(_mapPath);
                File.Move(tmp, _mapPath);
                lock (Sync) { _lastMapWriteUtc = File.GetLastWriteTimeUtc(_mapPath); }
            }
            catch (Exception e) { Log.Write("save map failed: " + e.Message); }
        }
    }

    internal static class Patches
    {
        private static Type _tmpTextType;
        private static PropertyInfo _tmpTextProp;
        private static Type _uguiTextType;
        private static PropertyInfo _uguiTextProp;
        private static MethodInfo _findAllMethod;
        private static long _nextSweepTick;
        private static bool _sweeping;

        public static int Install()
        {
            var harmony = new Harmony("loka.unity.translator");
            int count = 0;

            var tmpPrefix = new HarmonyMethod(typeof(Patches), "TextSetterPrefix");
            var maxVisPrefix = new HarmonyMethod(typeof(Patches), "MaxVisiblePrefix");
            var sweepPostfix = new HarmonyMethod(typeof(Patches), "CanvasSweepPostfix");

            _tmpTextType = AccessTools.TypeByName("TMPro.TMP_Text");
            if (_tmpTextType != null)
            {
                _tmpTextProp = AccessTools.Property(_tmpTextType, "text");
                var setTextProp = AccessTools.PropertySetter(_tmpTextType, "text");
                if (setTextProp != null)
                {
                    harmony.Patch(setTextProp, prefix: tmpPrefix);
                    count++;
                }
                var setTextMethod = AccessTools.Method(_tmpTextType, "SetText", new Type[] { typeof(string) });
                if (setTextMethod != null)
                {
                    harmony.Patch(setTextMethod, prefix: tmpPrefix);
                    count++;
                }
                var setMaxVis = AccessTools.PropertySetter(_tmpTextType, "maxVisibleCharacters");
                if (setMaxVis != null)
                {
                    harmony.Patch(setMaxVis, prefix: maxVisPrefix);
                    count++;
                }
            }

            _uguiTextType = AccessTools.TypeByName("UnityEngine.UI.Text");
            if (_uguiTextType != null)
            {
                _uguiTextProp = AccessTools.Property(_uguiTextType, "text");
                var uguiSetter = AccessTools.PropertySetter(_uguiTextType, "text");
                if (uguiSetter != null)
                {
                    harmony.Patch(uguiSetter, prefix: tmpPrefix);
                    count++;
                }
            }

            var resourcesType = AccessTools.TypeByName("UnityEngine.Resources");
            if (resourcesType != null)
            {
                _findAllMethod = AccessTools.Method(resourcesType, "FindObjectsOfTypeAll", new Type[] { typeof(Type) });
            }

            var canvasType = AccessTools.TypeByName("UnityEngine.Canvas");
            if (canvasType != null)
            {
                var sendCanvases = AccessTools.Method(canvasType, "SendWillRenderCanvases");
                if (sendCanvases != null)
                {
                    harmony.Patch(sendCanvases, postfix: sweepPostfix);
                    count++;
                }
            }

            return count;
        }

        private static void TextSetterPrefix(object __instance, ref string __0)
        {
            if (_sweeping) return;
            try
            {
                string original = __0;
                string translated = Translation.Translate(original);
                if (translated != null)
                {
                    __0 = translated;
                    if (__instance != null && original != null)
                    {
                        Translation.RecordRatio(__instance, original.Length, translated.Length);
                    }
                }
            }
            catch (Exception e) { Log.Write("setter prefix err: " + e.Message); }
        }

        private static void MaxVisiblePrefix(object __instance, ref int __0)
        {
            try { __0 = Translation.ScaleVisible(__instance, __0); }
            catch (Exception e) { Log.Write("maxvis err: " + e.Message); }
        }

        private static void SweepType(Type targetType, PropertyInfo textProp)
        {
            if (targetType == null || textProp == null || _findAllMethod == null) return;
            var arr = _findAllMethod.Invoke(null, new object[] { targetType }) as Array;
            if (arr == null) return;
            for (int i = 0; i < arr.Length; i++)
            {
                object obj = arr.GetValue(i);
                if (obj == null) continue;
                try
                {
                    var current = textProp.GetValue(obj, null) as string;
                    if (string.IsNullOrEmpty(current)) continue;
                    string translated = Translation.Translate(current);
                    if (translated != null && translated != current)
                    {
                        textProp.SetValue(obj, translated, null);
                        Translation.RecordRatio(obj, current.Length, translated.Length);
                    }
                }
                catch { }
            }
        }

        private static void CanvasSweepPostfix()
        {
            if (_sweeping) return;
            Translation.MaybeHotReload();
            long now = DateTime.UtcNow.Ticks;
            if (now < _nextSweepTick) return;
            _nextSweepTick = now + TimeSpan.TicksPerMillisecond * 500;
            _sweeping = true;
            try
            {
                SweepType(_tmpTextType, _tmpTextProp);
                SweepType(_uguiTextType, _uguiTextProp);
            }
            catch (Exception e) { Log.Write("sweep err: " + e.Message); }
            finally { _sweeping = false; }
        }
    }
}
