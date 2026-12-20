using TestStack.BDDfy;

namespace Howeva.Pilot;

[Trait("HowevaPilot", "Interruption")]
public class CompletedBeforeInterruptionTests
{
    private decimal _total;

    [Fact]
    public void CompletesCheckout()
    {
        this.Given(_ => EligibleBasket(), "Given an eligible basket")
            .When(_ => ApplyDiscount(), "When the discount is applied")
            .Then(_ => ConfirmTotal(), "Then the total is reduced")
            .BDDfy("Checkout completed before interruption");
    }

    private void EligibleBasket() => _total = 50m;
    private void ApplyDiscount() => _total -= 5m;
    private void ConfirmTotal() => Assert.Equal(45m, _total);
}

[Trait("HowevaPilot", "Interruption")]
public class InterruptedRunTests
{
    [Fact]
    public void WaitsForCheckoutService()
    {
        this.Given(_ => EligibleBasket(), "Given an eligible basket")
            .When(_ => WaitForService(), "When the checkout service is requested")
            .Then(_ => ConfirmResponse(), "Then the checkout service responds")
            .BDDfy("Checkout interrupted while waiting");
    }

    private static void EligibleBasket() { }

    private static void WaitForService()
    {
        var marker = Environment.GetEnvironmentVariable("HOWEVA_PILOT_WAITING_MARKER");
        if (string.IsNullOrEmpty(marker))
            return;
        File.WriteAllText(marker, "BDDfy entered the checkout service step.\n");
        Thread.Sleep(TimeSpan.FromSeconds(45));
    }

    private static void ConfirmResponse() { }
}
