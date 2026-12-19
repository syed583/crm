// PrimeXM reader for the CRM. READ ONLY: it lists the accounts the API login can see and reads their wallet history and position history. It never sends an
// account update, a deposit, a configuration change or a flush. Built with the .NET Framework compiler (tools/primexm/build.ps1), C# 5 syntax.
//
//   PxmReader.exe --env C:\crm\.env accounts
//   PxmReader.exe --env C:\crm\.env history   <account> <fromUnixMs> <toUnixMs>
//   PxmReader.exe --env C:\crm\.env positions <account> <fromUnixMs> <toUnixMs>
//
// Settings come from the .env file by name: PXM_RABBIT_HOST, PXM_RABBIT_PORT, PXM_RABBIT_SSL (optional: 1 or 0; default TLS unless the port is 5672), PXM_RABBIT_USER, PXM_RABBIT_PASSWORD, PXM_RABBIT_VHOST,
// PXM_RABBIT_EXCHANGE (broker) and PXM_XSERVER_USER, PXM_XSERVER_PASSWORD (API login). The portal login (PRIMEXM_USER, PRIMEXM_PASSWORD) is never read.
// No value of any setting is printed or logged: every message is cleaned of them first. Output is one JSON object per line on stdout.
// Exit codes: 0 done, 2 a setting is missing, 3 could not connect or log in, 4 a request failed, 5 a bad command.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using Google.Protobuf;
using Pxm.Api;
using Pxm.Api.Client;
using Pxm.Api.Client.Log;
using Pxm.Enums;

namespace PxmReader
{
    internal class QuietLogger : Logger
    {
        private readonly Func<string, string> _clean;
        public string LastError = "";

        public QuietLogger(Func<string, string> clean) : base(LogLevel.Error)
        {
            _clean = clean;
        }

        protected override void Print(string level, string message)
        {
            if (level == "error")
                LastError = _clean(message);          // kept to explain a failed connection; never written out as it is
        }
    }

    internal static class Program
    {
        private static readonly List<string> Secrets = new List<string>();
        private static readonly object Gate = new object();
        private static string ApiError = "";
        private static QuietLogger logger0;

        private static string Clean(string text)
        {
            if (text == null) return "";
            foreach (var s in Secrets)
                if (!string.IsNullOrEmpty(s) && s.Length >= 3) text = text.Replace(s, "***");
            return text;
        }

        private static Dictionary<string, string> ReadEnv(string path)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var raw in File.ReadAllLines(path))
            {
                var line = raw.Trim();
                if (line.Length == 0 || line[0] == '#') continue;
                var i = line.IndexOf('=');
                if (i <= 0) continue;
                var key = line.Substring(0, i).Trim();
                if (!key.StartsWith("PXM_RABBIT_") && !key.StartsWith("PXM_XSERVER_")) continue;     // only these settings are ever read
                var val = line.Substring(i + 1).Trim();
                if (val.Length >= 2 && ((val[0] == '"' && val[val.Length - 1] == '"') || (val[0] == '\'' && val[val.Length - 1] == '\''))) val = val.Substring(1, val.Length - 2);
                d[key] = val;
            }
            return d;
        }

        private static string J(string s)
        {
            var b = new StringBuilder("\"");
            foreach (var c in (s ?? ""))
            {
                if (c == '"') b.Append("\\\"");
                else if (c == '\\') b.Append("\\\\");
                else if (c < 32) b.Append("\\u" + ((int)c).ToString("x4"));
                else b.Append(c);
            }
            return b.Append('"').ToString();
        }

        private static string N(double v)
        {
            return v.ToString("R", CultureInfo.InvariantCulture);
        }

        private static void Out(string line)
        {
            lock (Gate) { Console.Out.WriteLine(line); }
        }

        private static int Fail(int code, string message)
        {
            Console.Error.WriteLine(Clean(message));
            return code;
        }

        private static int Main(string[] args)
        {
            string envPath = null;
            var rest = new List<string>();
            for (var i = 0; i < args.Length; i++)
            {
                if (args[i] == "--env" && i + 1 < args.Length) { envPath = args[++i]; continue; }
                rest.Add(args[i]);
            }
            if (envPath == null || rest.Count == 0) return Fail(5, "usage: PxmReader --env <.env file> accounts | history <account> <fromMs> <toMs> | positions <account> <fromMs> <toMs>");
            var cmd = rest[0];
            if (cmd != "accounts" && cmd != "history" && cmd != "positions" && cmd != "wallet-at" && cmd != "wallet-scan" && cmd != "wallet-walk") return Fail(5, "unknown command " + cmd);
            if (cmd == "wallet-walk" && rest.Count < 4) return Fail(5, "usage: wallet-walk <account> <fromMs> <toMs>");
            if (cmd == "wallet-scan" && rest.Count < 4) return Fail(5, "usage: wallet-scan <account> <fromMs> <toMs> [stepMs]");
            if (cmd == "wallet-at" && rest.Count < 3) return Fail(5, "usage: wallet-at <account> <toMs>");
            if ((cmd == "history" || cmd == "positions") && rest.Count < 4) return Fail(5, "usage: " + cmd + " <account> <fromMs> <toMs>");

            Dictionary<string, string> env;
            try { env = ReadEnv(envPath); }
            catch (Exception e) { return Fail(2, "the .env file could not be read: " + e.GetType().Name); }
            var need = new[] { "PXM_RABBIT_HOST", "PXM_RABBIT_USER", "PXM_RABBIT_PASSWORD", "PXM_RABBIT_VHOST", "PXM_RABBIT_EXCHANGE", "PXM_XSERVER_USER", "PXM_XSERVER_PASSWORD" };
            var missing = new List<string>();
            foreach (var k in need) if (!env.ContainsKey(k) || env[k].Length == 0) missing.Add(k);
            if (missing.Count > 0) return Fail(2, "missing in .env: " + string.Join(", ", missing.ToArray()));
            foreach (var k in need) if (k.EndsWith("USER") || k.EndsWith("PASSWORD") || k.EndsWith("HOST") || k.EndsWith("VHOST")) Secrets.Add(env[k]);

            var port = 5672;
            string p;
            if (env.TryGetValue("PXM_RABBIT_PORT", out p) && p.Length > 0 && !int.TryParse(p, out port)) return Fail(2, "PXM_RABBIT_PORT is not a number");
            string sslText;
            var ssl = port != 5672;                         // PrimeXM brokers answer TLS on every port but the plain 5672 (PXM_RABBIT_SSL=0 or 1 overrides)
            if (env.TryGetValue("PXM_RABBIT_SSL", out sslText) && sslText.Length > 0) ssl = sslText == "1" || sslText.ToLowerInvariant() == "true";

            var settings = new RabbitMqConnectionSettings(env["PXM_RABBIT_HOST"], port, ssl, env["PXM_RABBIT_USER"], env["PXM_RABBIT_PASSWORD"], env["PXM_RABBIT_VHOST"],
                env["PXM_RABBIT_EXCHANGE"], env["PXM_XSERVER_USER"], env["PXM_XSERVER_PASSWORD"], TimeSpan.FromHours(1));
            var logger = new QuietLogger(Clean);
            logger0 = logger;
            var client = new XCoreApiRabbitMqClient(logger, settings, Period.Sec30, Period.Sec10, 5);
            var authenticated = new ManualResetEvent(false);
            client.Authenticated += delegate (bool ok) { if (ok) authenticated.Set(); };
            client.Error += delegate (object sender, ErrorType t, string m) { ApiError = Clean(t + ": " + m); };
            try
            {
                client.Connect();
                var until = DateTime.UtcNow.AddSeconds(40);
                while (!client.IsAuthenticated && DateTime.UtcNow < until) authenticated.WaitOne(500);
                if (!client.IsAuthenticated)
                    return Fail(3, "could not connect or log in to PrimeXM" + (client.IsConnected ? " (connected to the broker, but the API login was not accepted)" : " (the broker could not be reached)")
                        + (ApiError.Length > 0 ? ": " + ApiError : (logger.LastError.Length > 0 ? ": " + logger.LastError : "")));
                if (cmd == "accounts") return Accounts(client);
                if (cmd == "wallet-at") return WalletAt(client, rest[1], rest[2]);
                if (cmd == "wallet-walk") return WalletWalk(client, rest[1], rest[2], rest[3]);
                if (cmd == "wallet-scan") return WalletScan(client, rest[1], rest[2], rest[3], rest.Count > 4 ? rest[4] : "3600000");
                long from, to;
                if (!long.TryParse(rest[2], out from) || !long.TryParse(rest[3], out to)) return Fail(5, "from and to are Unix milliseconds");
                return cmd == "history" ? History(client, rest[1], from, to) : Positions(client, rest[1], from, to);
            }
            catch (Exception e)
            {
                return Fail(4, e.GetType().Name + ": " + e.Message);
            }
            finally
            {
                try { client.Disconnect(); } catch (Exception) { }
            }
        }

        // The accounts this API login can see: the exposure/accounts stream sends them all in its first reply. Only the name and the currency are written.
        private static int Accounts(XCoreApiRabbitMqClient client)
        {
            var seen = new SortedDictionary<string, Account>(StringComparer.Ordinal);
            var last = Environment.TickCount;
            var got = false;
            client.Subscribe(AccountDataType.AccountData, delegate (IMessage m)
            {
                var r = (AccountApiResponse_Account)m;
                lock (Gate)
                {
                    foreach (var a in r.Data) seen[a.Name] = a.Clone();
                    got = true;
                    last = Environment.TickCount;
                }
            });
            var until = DateTime.UtcNow.AddSeconds(45);
            while (DateTime.UtcNow < until)
            {
                Thread.Sleep(300);
                lock (Gate) { if (got && Environment.TickCount - last > 4000) break; }
            }
            try { client.Unsubscribe(AccountDataType.AccountData); } catch (Exception) { }
            if (!got) return Fail(4, "no account list arrived within 45 seconds (this API login may see no accounts)");
            foreach (var kv in seen) Out("{\"kind\":\"account\",\"account\":" + J(kv.Key) + ",\"currency\":" + J(kv.Value.Currency) + ",\"balance\":" + N(kv.Value.Balance) + ",\"equity\":" + N(kv.Value.Equity)
                + ",\"now\":" + J(kv.Value.Now) + ",\"asked_at\":" + (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds + "}");
            return 0;
        }

        // Wallet history of one account, newest first, 20,000 rows per reply; NextMaxSeqId says there is more. Raw fields only, nothing is worked out here.
        private static int History(XCoreApiRabbitMqClient client, string account, long from, long to)
        {
            var maxSeq = 0;
            var pages = 0;
            var retries = 0;
            while (pages < 500)
            {
                AccountApiHistoryResponseAccountV2 resp = null;
                var done = new ManualResetEvent(false);
                client.RequestAccountHistoryV2(account, from, to, maxSeq, delegate (AccountApiHistoryResponseAccountV2 r) { resp = r; done.Set(); });
                if (!done.WaitOne(60000)) return Fail(4, "the history request timed out" + (ApiError.Length > 0 ? " (the API said: " + ApiError + ")" : "") + (logger0.LastError.Length > 0 ? " [" + logger0.LastError + "]" : ""));
                if (resp.Error)
                {
                    var msg = Clean(resp.Message);
                    if (msg.IndexOf("Too many", StringComparison.OrdinalIgnoreCase) >= 0 && retries++ < 10) { Thread.Sleep(5000); continue; }
                    return Fail(4, "history refused for " + account + ": " + msg);
                }
                retries = 0;
                pages++;
                foreach (var h in resp.Data)
                {
                    Out("{\"kind\":\"wallet\",\"account\":" + J(account) + ",\"seq\":" + h.SequenceId + ",\"time\":" + h.Time + ",\"source\":" + J(h.Source) + ",\"total\":" + N(h.Total)
                        + ",\"value\":" + N(h.Value) + ",\"comment\":" + J(h.Comment) + ",\"name\":" + J(h.Name) + ",\"balance\":" + N(h.Balance) + ",\"equity\":" + N(h.Equity)
                        + ",\"percentage\":" + N(h.Percentage) + ",\"currency\":" + J(h.Currency) + ",\"amount\":" + J(h.Amount) + ",\"prev\":" + h.Prev + ",\"cash\":" + N(h.Cash)
                        + ",\"comment2\":" + J(h.Comment2) + ",\"type\":" + h.Type + ",\"position_sequence\":" + h.PositionSequence + "}");
                }
                if (resp.NextMaxSeqId == 0) return 0;
                maxSeq = resp.NextMaxSeqId;
            }
            return Fail(4, "more than 500 pages of history: stopped");
        }

        // The wallet row of the account as of one moment (the older request: the latest wallet row at or before <toMs>, one row per account the login may see).
        private static int WalletAt(XCoreApiRabbitMqClient client, string account, string toText)
        {
            long to;
            if (!long.TryParse(toText, out to)) return Fail(5, "to is Unix milliseconds");
            AccountApiHistoryResponseAccount resp = null;
            var done = new ManualResetEvent(false);
            client.AccountHistoryRequest(account, 0, false, 0, to, delegate (AccountApiHistoryResponseAccount r) { resp = r; done.Set(); });
            if (!done.WaitOne(60000)) return Fail(4, "the wallet request timed out" + (ApiError.Length > 0 ? " (the API said: " + ApiError + ")" : ""));
            foreach (var h in resp.Data)
            {
                Out("{\"kind\":\"wallet\",\"asked_to\":" + to + ",\"account\":" + J(account) + ",\"seq\":" + h.SequenceId + ",\"time\":" + h.Time + ",\"source\":" + J(h.Source) + ",\"total\":" + N(h.Total)
                    + ",\"value\":" + N(h.Value) + ",\"comment\":" + J(h.Comment) + ",\"name\":" + J(h.Name) + ",\"balance\":" + N(h.Balance) + ",\"equity\":" + N(h.Equity)
                    + ",\"percentage\":" + N(h.Percentage) + ",\"currency\":" + J(h.Currency) + ",\"amount\":" + J(h.Amount) + ",\"prev\":" + h.Prev + ",\"cash\":" + N(h.Cash)
                    + ",\"comment2\":" + J(h.Comment2) + ",\"type\":" + h.Type + ",\"position_sequence\":" + h.PositionSequence + "}");
            }
            return 0;
        }

        // Walks the wallet back in time: asks for the latest row as of <toMs>, then as of one millisecond before that row, until <fromMs>. Every row that has a millisecond of its own is
        // read this way; rows that share a millisecond with a later row (the daily 22:00 profit and swap rows) cannot be asked for one by one, so the caller finds them as gaps in the
        // chain of `prev` and in the sequence numbers. One request per row, never more than <fromMs> back.
        private static int WalletWalk(XCoreApiRabbitMqClient client, string account, string fromText, string toText)
        {
            long from, to;
            if (!long.TryParse(fromText, out from) || !long.TryParse(toText, out to)) return Fail(5, "from and to are Unix milliseconds");
            var seen = new HashSet<int>();
            var at = to;
            while (at >= from)
            {
                AccountApiHistoryResponseAccount resp = null;
                var done = new ManualResetEvent(false);
                client.AccountHistoryRequest(account, 0, false, 0, at, delegate (AccountApiHistoryResponseAccount r) { resp = r; done.Set(); });
                if (!done.WaitOne(60000)) return Fail(4, "the wallet request timed out at " + at + (ApiError.Length > 0 ? " (the API said: " + ApiError + ")" : ""));
                if (resp.Data.Count == 0) break;
                long earliest = long.MaxValue;
                foreach (var h in resp.Data)
                {
                    if (h.Time < earliest) earliest = h.Time;
                    if (h.Time < from || !seen.Add(h.SequenceId)) continue;
                    Out("{\"kind\":\"wallet\",\"account\":" + J(account) + ",\"seq\":" + h.SequenceId + ",\"time\":" + h.Time + ",\"source\":" + J(h.Source) + ",\"total\":" + N(h.Total)
                        + ",\"value\":" + N(h.Value) + ",\"comment\":" + J(h.Comment) + ",\"balance\":" + N(h.Balance) + ",\"equity\":" + N(h.Equity) + ",\"currency\":" + J(h.Currency)
                        + ",\"amount\":" + J(h.Amount) + ",\"prev\":" + h.Prev + ",\"cash\":" + N(h.Cash) + ",\"comment2\":" + J(h.Comment2) + ",\"type\":" + h.Type + ",\"position_sequence\":" + h.PositionSequence + "}");
                }
                if (earliest == long.MaxValue || earliest - 1 >= at) break;
                at = earliest - 1;
            }
            return 0;
        }

        // The wallet rows seen when asking "as of" every <stepMs> from <fromMs> to <toMs>: a row is written once, the first time it is the latest row. The only way to
        // see the wallet of this XServer, which does not know the wallet history request (V2). Rows that share a millisecond are seen as the last of them.
        private static int WalletScan(XCoreApiRabbitMqClient client, string account, string fromText, string toText, string stepText)
        {
            long from, to, step;
            if (!long.TryParse(fromText, out from) || !long.TryParse(toText, out to) || !long.TryParse(stepText, out step) || step < 1000) return Fail(5, "from, to and step are Unix milliseconds");
            var seen = new HashSet<int>();
            for (var t = from; t <= to + step - 1; t += step)
            {
                var at = t > to ? to : t;
                AccountApiHistoryResponseAccount resp = null;
                var done = new ManualResetEvent(false);
                client.AccountHistoryRequest(account, 0, false, 0, at, delegate (AccountApiHistoryResponseAccount r) { resp = r; done.Set(); });
                if (!done.WaitOne(60000)) return Fail(4, "the wallet request timed out at " + at + (ApiError.Length > 0 ? " (the API said: " + ApiError + ")" : ""));
                foreach (var h in resp.Data)
                {
                    if (!seen.Add(h.SequenceId)) continue;
                    Out("{\"kind\":\"wallet\",\"asked_to\":" + at + ",\"account\":" + J(account) + ",\"seq\":" + h.SequenceId + ",\"time\":" + h.Time + ",\"source\":" + J(h.Source) + ",\"total\":" + N(h.Total)
                        + ",\"value\":" + N(h.Value) + ",\"comment\":" + J(h.Comment) + ",\"balance\":" + N(h.Balance) + ",\"equity\":" + N(h.Equity) + ",\"currency\":" + J(h.Currency)
                        + ",\"amount\":" + J(h.Amount) + ",\"prev\":" + h.Prev + ",\"cash\":" + N(h.Cash) + ",\"comment2\":" + J(h.Comment2) + ",\"type\":" + h.Type + ",\"position_sequence\":" + h.PositionSequence + "}");
                }
                if (at == to) break;
            }
            return 0;
        }

        // Position history of one account over the same range: its rows say what moved in which symbol. Paged by the smallest sequence number received.
        private static int Positions(XCoreApiRabbitMqClient client, string account, long from, long to)
        {
            var maxSeq = 0;
            var pages = 0;
            while (pages < 500)
            {
                AccountApiHistoryResponsePosition resp = null;
                var done = new ManualResetEvent(false);
                client.AccountPositionHistoryRequest(account, "", "", maxSeq, false, from, to, delegate (AccountApiHistoryResponsePosition r) { resp = r; done.Set(); });
                if (!done.WaitOne(60000)) return Fail(4, "the position history request timed out" + (ApiError.Length > 0 ? " (the API said: " + ApiError + ")" : ""));
                pages++;
                if (resp.Data.Count == 0) return 0;
                var min = int.MaxValue;
                foreach (var p in resp.Data)
                {
                    if (p.SequenceId < min) min = p.SequenceId;
                    Out("{\"kind\":\"position\",\"account\":" + J(p.Account) + ",\"seq\":" + p.SequenceId + ",\"time\":" + p.Time + ",\"balance\":" + N(p.Balance) + ",\"equity\":" + N(p.Equity)
                        + ",\"percentage\":" + N(p.Percentage) + ",\"mode\":" + p.Mode + ",\"comment\":" + J(p.Comment) + ",\"value_date\":" + J(p.ValueDate) + ",\"symbol\":" + J(p.Symbol)
                        + ",\"base\":" + N(p.Base) + ",\"quote\":" + N(p.Quote) + ",\"overflow\":" + N(p.Overflow) + ",\"open_pnl\":" + N(p.OpenPnl) + ",\"now\":" + J(p.Now)
                        + ",\"previous\":" + p.Previous + ",\"pos_sequence\":" + p.PosSequence + ",\"pos_delta\":" + N(p.PosDelta) + ",\"fifo_size\":" + N(p.FifoSize)
                        + ",\"fifo_tail\":" + N(p.FifoTail) + ",\"fifo_close\":" + N(p.FifoClose) + "}");
                }
                if (maxSeq != 0 && min >= maxSeq) return 0;        // no progress: stop rather than loop
                maxSeq = min;
            }
            return Fail(4, "more than 500 pages of position history: stopped");
        }
    }
}
