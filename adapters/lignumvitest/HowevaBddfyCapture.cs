using System;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Threading;
using TestStack.BDDfy;
using TestStack.BDDfy.Configuration;

namespace Howeva.LignumVitest;

/// <summary>Registers local structured reporting alongside the installed console reporter.</summary>
public static class HowevaBddfyCapture
{
    private static int _registered;

    public static void Configure()
    {
        var directory = Environment.GetEnvironmentVariable("HOWEVA_BDDFY_EVENTS");
        if (string.IsNullOrWhiteSpace(directory) || Interlocked.Exchange(ref _registered, 1) != 0)
            return;

        var capture = new Capture(directory);
        Configurator.Processors.Add(() => new CaptureProcessor(ProcessType.Firstly, capture.Prepare));
        Configurator.Processors.Add(() => new CaptureProcessor(ProcessType.BeforeReport, capture.Complete));
        Configurator.StepExecutor = new CaptureStepExecutor(Configurator.StepExecutor, capture);
    }

    private sealed class CaptureProcessor(ProcessType phase, Action<Story> process) : IProcessor
    {
        public ProcessType ProcessType => phase;

        public void Process(Story story) => process(story);
    }

    private sealed class CaptureStepExecutor(IStepExecutor executor, Capture capture) : IStepExecutor
    {
        public object Execute(Step step, object testObject)
        {
            capture.Start(step);
            return executor.Execute(step, testObject);
        }
    }

    private sealed class StoryCapture
    {
        public StoryCapture(Story story)
        {
            Metadata = story.Metadata;
            Scenarios = story.Scenarios.Select(scenario => new ScenarioCapture(scenario, this)).ToArray();
        }

        public StoryMetadata? Metadata { get; }
        public ScenarioCapture? Active { get; set; }
        public ScenarioCapture[] Scenarios { get; }
    }

    private sealed class ScenarioCapture(Scenario scenario, StoryCapture story)
    {
        public Scenario Scenario { get; } = scenario;
        public StoryCapture Story { get; } = story;
        public string Id { get; } = Guid.NewGuid().ToString();
        public bool Complete { get; set; }
    }

    private sealed class Capture(string directory)
    {
        private readonly ConditionalWeakTable<Story, StoryCapture> _stories = new();
        private readonly ConditionalWeakTable<Step, ScenarioCapture> _stepScenarios = new();
        private readonly string _starts = Path.Combine(directory, "starts");

        public void Prepare(Story story)
        {
            var capture = _stories.GetValue(story, key => new StoryCapture(key));
            foreach (var scenario in capture.Scenarios)
                foreach (var step in scenario.Scenario.Steps)
                    _stepScenarios.GetValue(step, _ => scenario);
        }

        public void Start(Step step)
        {
            if (!_stepScenarios.TryGetValue(step, out var scenario))
                return;
            var story = scenario.Story;
            lock (story)
            {
                if (story.Active == scenario)
                    return;
                // BDDfy 8 executes the rows of a story in order. At the first step of
                // the next row, the previous row's step results are final.
                if (story.Active is { } previous)
                    SaveCompletion(previous, story.Metadata);
                story.Active = scenario;
                Save(scenario, story.Metadata, started: true);
            }
        }

        public void Complete(Story story)
        {
            if (!_stories.TryGetValue(story, out var capture))
                return;
            lock (capture)
            {
                foreach (var scenario in capture.Scenarios)
                    SaveCompletion(scenario, capture.Metadata);
                _stories.Remove(story);
                foreach (var scenario in capture.Scenarios)
                    foreach (var step in scenario.Scenario.Steps)
                        _stepScenarios.Remove(step);
            }
        }

        private void SaveCompletion(ScenarioCapture capture, StoryMetadata? story)
        {
            if (!capture.Complete)
                capture.Complete = Save(capture, story, started: false);
        }

        private bool Save(ScenarioCapture capture, StoryMetadata? story, bool started)
        {
            var scenario = capture.Scenario;
            var destination = started ? _starts : directory;
            var eventPath = Path.Combine(destination, capture.Id + ".json");
            var temporaryPath = Path.Combine(destination, capture.Id + ".tmp");
            try
            {
                Directory.CreateDirectory(destination);
                var observation = new
                {
                    capture_version = 1,
                    event_id = capture.Id,
                    captured_at = DateTimeOffset.UtcNow,
                    test_class = scenario.TestObject?.GetType().FullName,
                    title = scenario.Title,
                    parameterized = scenario.Example != null,
                    case_id = scenario.Example?.Values
                        .FirstOrDefault(value => string.Equals(value.Header, "howevaCaseId", StringComparison.OrdinalIgnoreCase))?.GetValueAsString(),
                    status = started ? "Started" : scenario.Result.ToString(),
                    story = story is null ? null : new
                    {
                        title = story.Title,
                        as_a = story.Narrative1,
                        i_want = story.Narrative2,
                        so_that = story.Narrative3
                    },
                    steps = scenario.Steps.Select(step => new
                    {
                        title = step.Title,
                        order = step.ExecutionOrder.ToString(),
                        sub_order = step.ExecutionSubOrder,
                        reported = step.ShouldReport,
                        status = started ? null : step.Result.ToString(),
                        exception_type = started ? null : step.Exception?.GetType().FullName
                    }).ToArray()
                };
                using (var stream = new FileStream(temporaryPath, FileMode.CreateNew))
                {
                    JsonSerializer.Serialize(stream, observation);
                    stream.Flush(flushToDisk: true);
                }
                File.Move(temporaryPath, eventPath);
                return true;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException)
            {
                Console.Error.WriteLine($"Howeva BDDfy capture failed: {error.Message}");
                return false;
            }
            finally
            {
                try
                {
                    File.Delete(temporaryPath);
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException)
                {
                    Console.Error.WriteLine($"Howeva BDDfy could not remove a temporary capture: {error.Message}");
                }
            }
        }
    }
}
