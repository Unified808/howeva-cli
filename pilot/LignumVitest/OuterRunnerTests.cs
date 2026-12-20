namespace Howeva.Pilot;

public class SkippedCheckoutTests
{
    [Fact(Skip = "The external checkout service is unavailable in this pilot.")]
    public void CheckoutAgainstExternalService() => throw new NotSupportedException();
}

public class CheckoutFixtureTests
{
    public CheckoutFixtureTests() =>
        throw new InvalidOperationException("The test class constructor failed in this pilot.");

    [Fact]
    public void CheckoutWithFixture() => throw new NotSupportedException();
}
