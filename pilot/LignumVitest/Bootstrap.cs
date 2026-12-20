using System.Runtime.CompilerServices;
using Howeva.LignumVitest;
using LignumVitest.Testing;

internal static class Bootstrap
{
    [ModuleInitializer]
    internal static void Initialize()
    {
        LignumVitestBddfy.Configure();
        HowevaBddfyCapture.Configure();
    }
}
