#include <algorithm>
#include <iostream>
#include <vector>
using namespace std;

// Deliberately wrong: the answer is not reset between test groups.
int accumulated_days = 0;

void solve() {
    int n;
    cin >> n;
    vector<int> difficulty(n);
    for (int &x : difficulty) cin >> x;

    int days = 1;
    int previous_max = difficulty[0];
    int current_max = 0;
    for (int i = 1; i < n; ++i) {
        current_max = max(current_max, difficulty[i]);
        if (current_max > previous_max) {
            ++days;
            previous_max = current_max;
            current_max = 0;
        }
    }
    accumulated_days += days;
    cout << accumulated_days << '\n';
}

int main() {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    int t;
    cin >> t;
    while (t--) solve();
}
