# Checkout totals

As a customer
I want to see the basket total
So that I know how much I will pay

## Scenario: A valid discount is reflected

- Given an eligible basket
- When the discount is applied
- Then the total is reduced

## Scenario: A stale total fails the assertion

- Given an eligible basket
- When the total remains stale
- Then the total is reduced

## Scenario: Unavailable setup blocks checkout

- Given checkout setup is unavailable
- When the discount is applied
- Then the total is reduced
