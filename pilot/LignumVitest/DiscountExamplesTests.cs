using TestStack.BDDfy;

namespace Howeva.Pilot;

public class DiscountExamplesTests
{
    private decimal _total;

    [Fact]
    public void DiscountAppliesToExampleBasket()
    {
        object[][] rows =
        {
            new object[] { "standard", 50m, 45m },
            new object[] { "stale-expectation", 50m, 50m },
        };
        if (Environment.GetEnvironmentVariable("HOWEVA_PILOT_REVERSE_EXAMPLES") == "1")
            Array.Reverse(rows);
        var examples = new ExampleTable("howevaCaseId", "startingTotal", "expectedTotal");
        foreach (var row in rows)
            examples.Add(row);

        this.WithExamples(examples)
            .BDDfy("Discount applies to an example basket");
    }

    private void GivenBasket__howevaCaseId__StartsAt__startingTotal__(string howevaCaseId, decimal startingTotal)
    {
        Assert.False(string.IsNullOrWhiteSpace(howevaCaseId));
        _total = startingTotal;
    }

    private void WhenTheDiscountIsApplied() => _total *= 0.9m;

    private void ThenTheTotalIs__expectedTotal__(decimal expectedTotal) => Assert.Equal(expectedTotal, _total);
}
