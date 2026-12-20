using TestStack.BDDfy;

namespace Howeva.Pilot;

[Trait("HowevaPilot", "HardStop")]
public class HardStopExamplesTests
{
    private string _caseId = "";
    private decimal _total;

    [Fact]
    public void CheckoutsWithAStoppedWorker() =>
        this.WithExamples(new ExampleTable("howevaCaseId")
        {
            { "completed" },
            { "active" },
            { "queued" },
        }).BDDfy("Checkout examples during a hard stop");

    private void GivenCheckoutExample__howevaCaseId__(string howevaCaseId)
    {
        _caseId = howevaCaseId;
        _total = 50m;
    }

    private void WhenCheckoutRuns()
    {
        var marker = Environment.GetEnvironmentVariable("HOWEVA_PILOT_HARD_STOP_MARKER");
        if (_caseId == "active" && !string.IsNullOrEmpty(marker))
        {
            File.WriteAllText(marker, Environment.ProcessId.ToString(System.Globalization.CultureInfo.InvariantCulture));
            Thread.Sleep(TimeSpan.FromSeconds(45));
        }
        _total -= 5m;
    }

    private void ThenTheTotalIsReduced() => Assert.Equal(45m, _total);
}
