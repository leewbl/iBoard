# CommandLane

TLC reached 16 states and 29 steps. The chart draws 4 states and 5 arrows.
The chart does not draw 5 steps that stay in one chart state.

## SingleActive breaks
The shortest path has 2 steps:
0. Ready to receive a command
1. enqueue a command: One command running
2. enqueue a command: Multiple commands running

## Rules that hold
Conservation, NoDeadlock
