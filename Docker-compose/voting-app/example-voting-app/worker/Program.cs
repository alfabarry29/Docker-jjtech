using System;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Newtonsoft.Json;
using Npgsql;
using NpgsqlTypes;
using StackExchange.Redis;

namespace Worker
{
    public class Program
    {
        public static int Main(string[] args)
        {
            try
            {
                var passwordFile = Environment.GetEnvironmentVariable("POSTGRES_PASSWORD_FILE");
                var password = string.IsNullOrEmpty(passwordFile)
                    ? Environment.GetEnvironmentVariable("POSTGRES_PASSWORD")
                    : File.ReadAllText(passwordFile).TrimEnd('\r', '\n');
                if (string.IsNullOrEmpty(password))
                {
                    Console.Error.WriteLine("A PostgreSQL password is required");
                    return 1;
                }

                var settings = new NpgsqlConnectionStringBuilder
                {
                    Host = "db",
                    Username = "postgres",
                    Database = "postgres",
                    Password = password,
                    Timeout = 5,
                    CommandTimeout = 5
                };

                using var stopping = new CancellationTokenSource();
                using var termination = PosixSignalRegistration.Create(PosixSignal.SIGTERM, context =>
                {
                    context.Cancel = true;
                    stopping.Cancel();
                });
                using var interrupt = PosixSignalRegistration.Create(PosixSignal.SIGINT, context =>
                {
                    context.Cancel = true;
                    stopping.Cancel();
                });

                ProcessVotes(settings.ConnectionString, stopping.Token);
                return 0;
            }
            catch (PostgresException ex)
            {
                Console.Error.WriteLine($"Worker failed (PostgreSQL {ex.SqlState})");
                return 1;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"Worker failed ({ex.GetType().Name}): {ex.StackTrace}");
                return 1;
            }
        }

        private static void ProcessVotes(string connectionString, CancellationToken stopping)
        {
            var redisOptions = ConfigurationOptions.Parse("redis");
            redisOptions.AbortOnConnectFail = false;
            redisOptions.ConnectTimeout = 5000;
            redisOptions.SyncTimeout = 5000;
            using var redis = ConnectionMultiplexer.Connect(redisOptions);
            using var database = new NpgsqlConnection(connectionString);
            var queue = redis.GetDatabase();
            var consumer = Guid.NewGuid().ToString("N");
            Console.WriteLine($"Vote consumer {consumer}");
            RedisValue claimCursor = "0-0";
            StreamEntry? pending = null;
            var groupReady = false;
            var schemaReady = false;
            var attempts = 0;

            while (!stopping.IsCancellationRequested)
            {
                try
                {
                    if (database.State != System.Data.ConnectionState.Open)
                    {
                        database.Open();
                        if (!schemaReady)
                        {
                            EnsureSchema(database);
                            schemaReady = true;
                        }
                    }

                    if (!groupReady)
                    {
                        try
                        {
                            queue.StreamCreateConsumerGroup(VoteStream, Group, "0-0", createStream: true);
                        }
                        catch (RedisServerException ex) when (ex.Message.StartsWith("BUSYGROUP ", StringComparison.Ordinal))
                        {
                            // An earlier Worker already created the group.
                        }
                        groupReady = true;
                        claimCursor = "0-0";
                    }

                    if (!pending.HasValue)
                    {
                        var claimed = queue.StreamAutoClaim(VoteStream, Group, consumer, 10_000, claimCursor, count: 1);
                        claimCursor = claimed.NextStartId;
                        var entries = claimed.ClaimedEntries;
                        if (entries.Length == 0)
                        {
                            entries = queue.StreamReadGroup(VoteStream, Group, consumer, ">", count: 1);
                        }

                        if (entries.Length == 0)
                        {
                            stopping.WaitHandle.WaitOne(100);
                            continue;
                        }
                        pending = entries[0];
                        attempts = 0;
                    }

                    var entry = pending.Value;
                    ApplyVote(database, entry);
                    // The PostgreSQL transaction, including quarantine or an idempotent replay, committed.
                    queue.Execute("XACKDEL", VoteStream, Group, "ACKED", "IDS", 1, entry.Id);
                    pending = null;
                }
                catch (Exception ex) when (ex is SocketException ||
                    ex is TimeoutException && ex is not RedisTimeoutException ||
                    ex is NpgsqlException postgres && (postgres.IsTransient || IsDatabaseRetryable(postgres)))
                {
                    database.Close();
                    if (pending.HasValue && ++attempts >= 3)
                    {
                        Console.Error.WriteLine($"Vote event {pending.Value.Id}: left pending for reclaim");
                        pending = null;
                    }
                    stopping.WaitHandle.WaitOne(1000);
                }
                catch (Exception ex) when (ex is RedisConnectionException or RedisTimeoutException ||
                    ex is RedisServerException && ex.Message.StartsWith("NOGROUP ", StringComparison.Ordinal))
                {
                    groupReady = false;
                    Console.Error.WriteLine("Waiting for Redis");
                    stopping.WaitHandle.WaitOne(1000);
                }
            }
        }

        private const string VoteStream = "votes-stream";
        private const string Group = "vote-workers";

        private static void EnsureSchema(NpgsqlConnection connection)
        {
            using var transaction = connection.BeginTransaction();
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = @"
                SELECT pg_advisory_xact_lock(5102);
                CREATE TABLE IF NOT EXISTS votes (
                    id VARCHAR(255) NOT NULL UNIQUE, vote VARCHAR(255) NOT NULL
                );
                ALTER TABLE votes ADD COLUMN IF NOT EXISTS event_ms NUMERIC(20, 0) NOT NULL DEFAULT 0,
                                  ADD COLUMN IF NOT EXISTS event_sequence NUMERIC(20, 0) NOT NULL DEFAULT 0;
                CREATE TABLE IF NOT EXISTS vote_events (
                    event_id TEXT PRIMARY KEY,
                    payload_digest TEXT NOT NULL,
                    voter_id VARCHAR(255),
                    vote VARCHAR(1),
                    outcome TEXT NOT NULL CHECK (outcome IN ('applied', 'stale', 'quarantined')),
                    malformed_payload BYTEA,
                    quarantine_reason TEXT
                )";
            command.ExecuteNonQuery();
            transaction.Commit();
        }

        private static void ApplyVote(NpgsqlConnection connection, StreamEntry entry)
        {
            var payload = Array.Find(entry.Values, field => field.Name == "payload").Value;
            var bytes = payload.IsNull ? null : (byte[])payload;
            var digest = bytes is null ? "missing" : Convert.ToHexString(SHA256.HashData(bytes));
            var definition = new { vote = "", voter_id = "" };
            var vote = definition;
            try
            {
                vote = bytes is null ? null : JsonConvert.DeserializeAnonymousType(new UTF8Encoding(false, true).GetString(bytes), definition);
            }
            catch (Exception ex) when (ex is JsonException or DecoderFallbackException)
            {
                vote = null;
            }

            var valid = vote is not null && vote.vote is "a" or "b" &&
                !string.IsNullOrEmpty(vote.voter_id) && vote.voter_id.Length <= 255 &&
                !vote.voter_id.Contains('\0');
            var eventId = entry.Id.ToString();
            using var transaction = connection.BeginTransaction();
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = @"
                INSERT INTO vote_events (event_id, payload_digest, voter_id, vote, outcome, malformed_payload, quarantine_reason)
                VALUES (@event, @digest, @voter, @vote, @outcome, @payload, @reason)
                ON CONFLICT (event_id) DO NOTHING";
            command.Parameters.AddWithValue("event", eventId);
            command.Parameters.AddWithValue("digest", digest);
            command.Parameters.AddWithValue("voter", NpgsqlDbType.Varchar, valid ? vote.voter_id : DBNull.Value);
            command.Parameters.AddWithValue("vote", NpgsqlDbType.Varchar, valid ? vote.vote : DBNull.Value);
            command.Parameters.AddWithValue("outcome", valid ? "stale" : "quarantined");
            command.Parameters.AddWithValue("payload", NpgsqlDbType.Bytea, !valid && bytes is not null ? (object)bytes : DBNull.Value);
            command.Parameters.AddWithValue("reason", NpgsqlDbType.Text, valid ? DBNull.Value : "missing or invalid vote payload");
            var inserted = command.ExecuteNonQuery() == 1;

            if (!inserted)
            {
                command.CommandText = "SELECT payload_digest FROM vote_events WHERE event_id = @event";
                if (!string.Equals(command.ExecuteScalar() as string, digest, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException($"Vote event {eventId} conflicts with the durable ledger");
                }
            }
            else if (valid)
            {
                var id = eventId.Split('-');
                command.Parameters.AddWithValue("milliseconds", (decimal)ulong.Parse(id[0], CultureInfo.InvariantCulture));
                command.Parameters.AddWithValue("sequence", (decimal)ulong.Parse(id[1], CultureInfo.InvariantCulture));
                command.CommandText = @"
                    INSERT INTO votes (id, vote, event_ms, event_sequence)
                    VALUES (@voter, @vote, @milliseconds, @sequence)
                    ON CONFLICT (id) DO UPDATE
                    SET vote = EXCLUDED.vote, event_ms = EXCLUDED.event_ms, event_sequence = EXCLUDED.event_sequence
                    WHERE (votes.event_ms, votes.event_sequence) < (EXCLUDED.event_ms, EXCLUDED.event_sequence)";
                if (command.ExecuteNonQuery() == 1)
                {
                    command.CommandText = "UPDATE vote_events SET outcome = 'applied' WHERE event_id = @event";
                    command.ExecuteNonQuery();
                }
            }
            transaction.Commit();
        }

        private static bool IsDatabaseRetryable(NpgsqlException exception)
        {
            return exception is PostgresException postgres &&
                postgres.SqlState is "57P01" or "57P02" or "57P03" or "57014" or "40P01" or "40001";
        }
    }
}
