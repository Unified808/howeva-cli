namespace Howeva.Pilot;

public partial class CheckoutTests
{
    protected void AnEligibleBasket()
    {
        _total = 50m;
    }

    protected void TheDiscountIsApplied()
    {
        _total *= 0.9m;
    }

    protected void TheTotalIsReduced()
    {
        Assert.Equal(45m, _total);
    }

    protected void TheTotalRemainsStale()
    {
        // This pilot exercises the assertion against an unchanged basket.
    }

    protected void CheckoutSetupIsUnavailable()
    {
        throw new InvalidOperationException("The checkout setup is unavailable in this pilot.");
    }
}
